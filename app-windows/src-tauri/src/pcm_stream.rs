//! Audio PCM stream writer and `data/sck_stream.json` manifest publisher.
//!
//! Speaks the exact file protocol consumed by `src/audio.py::TapStreamCapture`:
//! growing mono `s16le` `.pcm` files in a per-session directory plus an atomic
//! JSON manifest (`engine: "wasapi"`) published only after the first real bytes
//! reach disk.

use serde::{Deserialize, Serialize};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

static SESSION_SEQ: AtomicU64 = AtomicU64::new(1);

#[cfg(windows)]
use std::os::windows::fs::OpenOptionsExt;

/// Windows sharing flags: allow concurrent readers, writers, and deletion so
/// Python's `TapStreamCapture` and post-meeting cleanup never hit WinError 32.
#[cfg(windows)]
const WIN_SHARE_ALL: u32 = 0x1 | 0x2 | 0x4;

/// Flush threshold in bytes (~25 ms at 16 kHz or ~8 ms at 48 kHz mono s16le).
const FLUSH_EVERY_BYTES: usize = 800;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StreamManifest {
    pub engine: String,
    pub session: String,
    pub samplerate: u32,
    pub system: String,
    pub system_rate: u32,
    pub system_start: u64,
    pub system_bytes: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mic: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mic_rate: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mic_start: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mic_bytes: Option<u64>,
}

/// Growing raw `s16le` mono PCM file shared safely with Python readers.
pub struct PcmSink {
    path: PathBuf,
    file: File,
    rate: u32,
    bytes_written: u64,
    pending_flush: usize,
}

impl PcmSink {
    pub fn create(path: PathBuf, rate: u32) -> io::Result<Self> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut opts = OpenOptions::new();
        opts.create(true).write(true).truncate(true);
        #[cfg(windows)]
        {
            opts.share_mode(WIN_SHARE_ALL);
        }
        let file = opts.open(&path)?;
        Ok(Self {
            path,
            file,
            rate,
            bytes_written: 0,
            pending_flush: 0,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn rate(&self) -> u32 {
        self.rate
    }

    pub fn bytes_written(&self) -> u64 {
        self.bytes_written
    }

    /// Write raw `s16le` bytes; drops a trailing odd byte so sample alignment
    /// is never broken for readers.
    pub fn write_pcm(&mut self, data: &[u8]) -> io::Result<usize> {
        let even_len = data.len() & !1;
        if even_len == 0 {
            return Ok(0);
        }
        self.file.write_all(&data[..even_len])?;
        self.bytes_written += even_len as u64;
        self.pending_flush += even_len;
        if self.pending_flush >= FLUSH_EVERY_BYTES {
            self.file.flush()?;
            self.pending_flush = 0;
        }
        Ok(even_len)
    }

    pub fn flush(&mut self) -> io::Result<()> {
        self.file.flush()?;
        self.pending_flush = 0;
        Ok(())
    }
}

/// Manages one capture session's PCM files and `data/sck_stream.json`.
pub struct StreamSession {
    session_id: String,
    manifest_path: PathBuf,
    session_dir: PathBuf,
    pub system: PcmSink,
    pub mic: Option<PcmSink>,
    published: bool,
}

impl StreamSession {
    pub fn start(data_root: &Path, system_rate: u32, mic_rate: Option<u32>) -> io::Result<Self> {
        let data_dir = data_root.join("data");
        let manifest_path = data_dir.join("sck_stream.json");
        // Remove any stale manifest left by a previously crashed session.
        let _ = fs::remove_file(&manifest_path);

        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis();
        let pid = std::process::id();
        let seq = SESSION_SEQ.fetch_add(1, Ordering::Relaxed);
        let session_id = format!("win_{ts}_{pid}_{seq}");
        let session_dir = data_dir.join("audio_sessions").join(&session_id);
        fs::create_dir_all(&session_dir)?;

        let system = PcmSink::create(session_dir.join("system.pcm"), system_rate)?;
        let mic = match mic_rate {
            Some(rate) => Some(PcmSink::create(session_dir.join("mic.pcm"), rate)?),
            None => None,
        };
        Ok(Self {
            session_id,
            manifest_path,
            session_dir,
            system,
            mic,
            published: false,
        })
    }

    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    pub fn manifest_path(&self) -> &Path {
        &self.manifest_path
    }

    pub fn session_dir(&self) -> &Path {
        &self.session_dir
    }

    pub fn is_published(&self) -> bool {
        self.published
    }

    /// Atomically publish `data/sck_stream.json` once `system` has written real
    /// bytes (matching `SystemAudioCapture.swift` / `src/audio.py` contract).
    pub fn publish_manifest(&mut self) -> io::Result<StreamManifest> {
        self.system.flush()?;
        if let Some(m) = self.mic.as_mut() {
            m.flush()?;
        }
        let manifest = StreamManifest {
            engine: "wasapi".to_string(),
            session: self.session_id.clone(),
            samplerate: self.system.rate(),
            system: self.system.path().to_string_lossy().into_owned(),
            system_rate: self.system.rate(),
            system_start: 0,
            system_bytes: self.system.bytes_written(),
            mic: self
                .mic
                .as_ref()
                .map(|m| m.path().to_string_lossy().into_owned()),
            mic_rate: self.mic.as_ref().map(|m| m.rate()),
            mic_start: self.mic.as_ref().map(|_| 0),
            mic_bytes: self.mic.as_ref().map(|m| m.bytes_written()),
        };
        write_manifest_atomic(&self.manifest_path, &manifest)?;
        self.published = true;
        Ok(manifest)
    }

    /// Remove `sck_stream.json` only if it still belongs to this session, so a
    /// delayed drop can never clobber a newer capture session's manifest.
    pub fn clear_manifest(&mut self) {
        if let Ok(raw) = fs::read_to_string(&self.manifest_path) {
            if let Ok(parsed) = serde_json::from_str::<StreamManifest>(&raw) {
                if parsed.session == self.session_id {
                    let _ = fs::remove_file(&self.manifest_path);
                }
            }
        }
        self.published = false;
    }
}

impl Drop for StreamSession {
    fn drop(&mut self) {
        if self.published {
            self.clear_manifest();
        }
    }
}

fn write_manifest_atomic(path: &Path, manifest: &StreamManifest) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let payload = serde_json::to_vec_pretty(manifest)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let tmp = path.with_extension(format!("json.tmp.{}", std::process::id()));
    {
        let mut f = File::create(&tmp)?;
        f.write_all(&payload)?;
        f.flush()?;
    }
    // Rust's std::fs::rename uses MoveFileExW(MOVEFILE_REPLACE_EXISTING) on
    // Windows, so we never pre-delete the target (no missing-manifest window).
    // Retry briefly if an antivirus or reader momentarily holds the target.
    #[cfg(windows)]
    {
        for attempt in 0..8 {
            match fs::rename(&tmp, path) {
                Ok(()) => return Ok(()),
                Err(_) if attempt < 7 => std::thread::sleep(Duration::from_millis(20)),
                Err(e) => {
                    let _ = fs::remove_file(&tmp);
                    return Err(e);
                }
            }
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        if let Err(e) = fs::rename(&tmp, path) {
            let _ = fs::remove_file(&tmp);
            return Err(e);
        }
        Ok(())
    }
}

/// Convert interleaved little-endian IEEE `f32` PCM (`channels` >= 1) to mono `s16le`.
pub fn f32_interleaved_to_mono_s16le(bytes: &[u8], channels: usize) -> Vec<u8> {
    if channels == 0 {
        return Vec::new();
    }
    let frame_bytes = channels * 4;
    let frames = bytes.len() / frame_bytes;
    let mut out = Vec::with_capacity(frames * 2);
    let inv_ch = 1.0_f32 / (channels as f32);
    for frame in bytes.chunks_exact(frame_bytes) {
        let mut sum = 0.0_f32;
        for sample_bytes in frame.chunks_exact(4) {
            let v = f32::from_le_bytes([
                sample_bytes[0],
                sample_bytes[1],
                sample_bytes[2],
                sample_bytes[3],
            ]);
            if v.is_finite() {
                sum += v;
            }
        }
        let mono = (sum * inv_ch).clamp(-1.0, 1.0);
        let scaled = (mono * 32767.0).round() as i16;
        out.extend_from_slice(&scaled.to_le_bytes());
    }
    out
}

/// Convert interleaved little-endian `i16` PCM (`channels` >= 1) to mono `s16le`.
pub fn i16_interleaved_to_mono_s16le(bytes: &[u8], channels: usize) -> Vec<u8> {
    if channels == 0 {
        return Vec::new();
    }
    let frame_bytes = channels * 2;
    let frames = bytes.len() / frame_bytes;
    let mut out = Vec::with_capacity(frames * 2);
    for frame in bytes.chunks_exact(frame_bytes) {
        let mut sum: i32 = 0;
        for sample_bytes in frame.chunks_exact(2) {
            sum += i16::from_le_bytes([sample_bytes[0], sample_bytes[1]]) as i32;
        }
        let mono = (sum / (channels as i32)).clamp(i16::MIN as i32, i16::MAX as i32) as i16;
        out.extend_from_slice(&mono.to_le_bytes());
    }
    out
}

/// Produce a live synthetic dual-channel stream (440 Hz system, 660 Hz mic)
/// for end-to-end Rust -> Python `TapStreamCapture` verification on Windows CI.
pub fn run_synthetic_stream(
    data_root: &Path,
    duration: Duration,
    sample_rate: u32,
    mut on_published: impl FnMut(&StreamManifest),
) -> io::Result<u64> {
    let mut session = StreamSession::start(data_root, sample_rate, Some(sample_rate))?;
    let chunk_ms = 50_u64;
    let samples_per_chunk = ((sample_rate as u64) * chunk_ms / 1000).max(160) as usize;
    let total_chunks = ((duration.as_millis() as u64) / chunk_ms).max(4);
    let mut sample_idx: u64 = 0;
    let mut total_bytes: u64 = 0;

    for chunk in 0..total_chunks {
        let mut sys_buf = Vec::with_capacity(samples_per_chunk * 2);
        let mut mic_buf = Vec::with_capacity(samples_per_chunk * 2);
        for _ in 0..samples_per_chunk {
            let t = (sample_idx as f64) / (sample_rate as f64);
            let s_val = ((2.0 * std::f64::consts::PI * 440.0 * t).sin() * 8000.0) as i16;
            let m_val = ((2.0 * std::f64::consts::PI * 660.0 * t).sin() * 6000.0) as i16;
            sys_buf.extend_from_slice(&s_val.to_le_bytes());
            mic_buf.extend_from_slice(&m_val.to_le_bytes());
            sample_idx += 1;
        }
        total_bytes += session.system.write_pcm(&sys_buf)? as u64;
        if let Some(m) = session.mic.as_mut() {
            m.write_pcm(&mic_buf)?;
        }
        if chunk == 0 {
            let manifest = session.publish_manifest()?;
            on_published(&manifest);
        }
        std::thread::sleep(Duration::from_millis(chunk_ms));
    }
    session.system.flush()?;
    if let Some(m) = session.mic.as_mut() {
        m.flush()?;
    }
    Ok(total_bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn f32_stereo_mix_clips_and_ignores_nan() {
        let samples: [f32; 6] = [0.5, -0.5, 2.0, 2.0, f32::NAN, 0.5];
        let mut raw = Vec::new();
        for s in samples {
            raw.extend_from_slice(&s.to_le_bytes());
        }
        let mono = f32_interleaved_to_mono_s16le(&raw, 2);
        assert_eq!(mono.len(), 6);
        let s0 = i16::from_le_bytes([mono[0], mono[1]]);
        let s1 = i16::from_le_bytes([mono[2], mono[3]]);
        let s2 = i16::from_le_bytes([mono[4], mono[5]]);
        assert_eq!(s0, 0);
        assert_eq!(s1, 32767);
        assert!((s2 - 8192).abs() <= 1, "expected ~8192, got {s2}");
    }

    #[test]
    fn i16_stereo_mix_averages_without_overflow() {
        let samples: [i16; 4] = [30000, 30000, -32768, -32768];
        let mut raw = Vec::new();
        for s in samples {
            raw.extend_from_slice(&s.to_le_bytes());
        }
        let mono = i16_interleaved_to_mono_s16le(&raw, 2);
        assert_eq!(i16::from_le_bytes([mono[0], mono[1]]), 30000);
        assert_eq!(i16::from_le_bytes([mono[2], mono[3]]), -32768);
    }

    #[test]
    fn session_publishes_manifest_and_clears_on_drop() {
        let tmp = tempfile::tempdir().unwrap();
        let manifest_path;
        {
            let mut session = StreamSession::start(tmp.path(), 48000, Some(48000)).unwrap();
            manifest_path = session.manifest_path().to_path_buf();
            assert!(!manifest_path.exists());
            let written = session.system.write_pcm(&[1, 2, 3, 4, 5]).unwrap();
            assert_eq!(written, 4); // odd byte dropped for s16le alignment
            session.mic.as_mut().unwrap().write_pcm(&[6, 7, 8, 9]).unwrap();

            let m = session.publish_manifest().unwrap();
            assert_eq!(m.engine, "wasapi");
            assert_eq!(m.samplerate, 48000);
            assert_eq!(m.system_bytes, 4);
            assert_eq!(m.mic_bytes, Some(4));
            assert!(manifest_path.exists());

            let parsed: StreamManifest =
                serde_json::from_str(&fs::read_to_string(&manifest_path).unwrap()).unwrap();
            assert_eq!(parsed, m);
        }
        assert!(!manifest_path.exists(), "manifest must be cleared on drop");
    }

    #[test]
    fn old_session_drop_does_not_clobber_newer_manifest() {
        let tmp = tempfile::tempdir().unwrap();
        let mut s1 = StreamSession::start(tmp.path(), 16000, None).unwrap();
        s1.system.write_pcm(&[1, 2, 3, 4]).unwrap();
        let m1 = s1.publish_manifest().unwrap();

        let mut s2 = StreamSession::start(tmp.path(), 16000, None).unwrap();
        assert!(
            !s2.manifest_path().exists(),
            "start() must clear previous stale manifest"
        );
        s2.system.write_pcm(&[5, 6, 7, 8]).unwrap();
        let m2 = s2.publish_manifest().unwrap();
        assert_ne!(m1.session, m2.session);

        drop(s1);
        assert!(
            s2.manifest_path().exists(),
            "dropping older session must not delete newer session's manifest"
        );
        let parsed: StreamManifest =
            serde_json::from_str(&fs::read_to_string(s2.manifest_path()).unwrap()).unwrap();
        assert_eq!(parsed.session, m2.session);
    }

    #[test]
    fn synthetic_stream_publishes_and_grows() {
        let tmp = tempfile::tempdir().unwrap();
        let mut saw_manifest = false;
        let bytes = run_synthetic_stream(tmp.path(), Duration::from_millis(250), 16000, |m| {
            saw_manifest = m.engine == "wasapi" && m.system_bytes > 0 && m.mic.is_some();
        })
        .unwrap();
        assert!(saw_manifest);
        assert!(bytes >= 6400);
    }
}
