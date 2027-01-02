//! Windows DPAPI wrapper for encrypting API keys at rest per user account.
//! Uses `crypt32.dll` (`CryptProtectData` / `CryptUnprotectData`) and
//! `kernel32.dll` (`LocalFree`) directly so no plaintext key ever hits disk.

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;

#[cfg(target_os = "windows")]
mod win {
    use std::ffi::c_void;
    use std::ptr;

    #[repr(C)]
    struct DataBlob {
        cb_data: u32,
        pb_data: *mut u8,
    }

    #[link(name = "crypt32")]
    extern "system" {
        fn CryptProtectData(
            p_data_in: *const DataBlob,
            sz_data_descr: *const u16,
            p_optional_entropy: *const DataBlob,
            pv_reserved: *mut c_void,
            p_prompt_struct: *mut c_void,
            dw_flags: u32,
            p_data_out: *mut DataBlob,
        ) -> i32;

        fn CryptUnprotectData(
            p_data_in: *const DataBlob,
            ppsz_data_descr: *mut *mut u16,
            p_optional_entropy: *const DataBlob,
            pv_reserved: *mut c_void,
            p_prompt_struct: *mut c_void,
            dw_flags: u32,
            p_data_out: *mut DataBlob,
        ) -> i32;
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn LocalFree(h_mem: *mut c_void) -> *mut c_void;
    }

    const CRYPTPROTECT_UI_FORBIDDEN: u32 = 0x1;

    pub fn protect(plain: &[u8]) -> Result<Vec<u8>, String> {
        let mut data_in = DataBlob {
            cb_data: plain.len() as u32,
            pb_data: plain.as_ptr() as *mut u8,
        };
        let mut data_out = DataBlob {
            cb_data: 0,
            pb_data: ptr::null_mut(),
        };
        let ok = unsafe {
            CryptProtectData(
                &mut data_in,
                ptr::null(),
                ptr::null(),
                ptr::null_mut(),
                ptr::null_mut(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut data_out,
            )
        };
        if ok == 0 || data_out.pb_data.is_null() {
            return Err("Windows DPAPI CryptProtectData 失败".to_string());
        }
        let slice = unsafe { std::slice::from_raw_parts(data_out.pb_data, data_out.cb_data as usize) };
        let encrypted = slice.to_vec();
        unsafe {
            LocalFree(data_out.pb_data as *mut c_void);
        }
        Ok(encrypted)
    }

    pub fn unprotect(cipher: &[u8]) -> Result<Vec<u8>, String> {
        let mut data_in = DataBlob {
            cb_data: cipher.len() as u32,
            pb_data: cipher.as_ptr() as *mut u8,
        };
        let mut data_out = DataBlob {
            cb_data: 0,
            pb_data: ptr::null_mut(),
        };
        let ok = unsafe {
            CryptUnprotectData(
                &mut data_in,
                ptr::null_mut(),
                ptr::null(),
                ptr::null_mut(),
                ptr::null_mut(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut data_out,
            )
        };
        if ok == 0 || data_out.pb_data.is_null() {
            return Err("Windows DPAPI CryptUnprotectData 失败".to_string());
        }
        let slice = unsafe { std::slice::from_raw_parts(data_out.pb_data, data_out.cb_data as usize) };
        let plain = slice.to_vec();
        unsafe {
            LocalFree(data_out.pb_data as *mut c_void);
        }
        Ok(plain)
    }
}

pub fn encrypt_secret(secret: &str) -> Result<String, String> {
    let trimmed = secret.trim();
    if trimmed.is_empty() {
        return Ok(String::new());
    }
    #[cfg(target_os = "windows")]
    {
        let raw = win::protect(trimmed.as_bytes())?;
        Ok(format!("dpapi:{}", BASE64.encode(raw)))
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = trimmed;
        Err("当前平台暂未实现安全密钥存储".to_string())
    }
}

pub fn decrypt_secret(encoded: &str) -> Result<String, String> {
    let trimmed = encoded.trim();
    if trimmed.is_empty() {
        return Ok(String::new());
    }
    #[cfg(target_os = "windows")]
    {
        let b64 = trimmed
            .strip_prefix("dpapi:")
            .ok_or_else(|| "密钥存储格式非 DPAPI 密文，已拒绝读取明文".to_string())?;
        let cipher = BASE64
            .decode(b64)
            .map_err(|e| format!("DPAPI 密文 Base64 解码失败: {e}"))?;
        let plain = win::unprotect(&cipher)?;
        String::from_utf8(plain).map_err(|e| format!("DPAPI 明文 UTF-8 解码失败: {e}"))
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = trimmed;
        Err("当前平台暂未实现安全密钥解密".to_string())
    }
}
