//! Windows WASAPI loopback (system audio) + microphone capture driver and device
//! inventory diagnostic. Compiles cleanly on non-Windows hosts with safe stubs
//! so the crate can be tested cross-platform.

use crate::pcm_stream::{StreamManifest, StreamSession};
use serde::{Deserialize, Serialize};
use std::io;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioDeviceInfo {
    pub name: String,
    pub direction: String,
    pub state: String,
    pub is_default: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioInventory {
    pub platform: String,
    pub wasapi_supported: bool,
    pub default_render: Option<String>,
    pub default_capture: Option<String>,
    pub devices: Vec<AudioDeviceInfo>,
    pub error: Option<String>,
}

/// Inspect audio endpoints for diagnostics (`charoite-win-diag devices` and UI).
pub fn list_audio_devices() -> AudioInventory {
    #[cfg(windows)]
    {
        list_wasapi_devices_win()
    }
    #[cfg(not(windows))]
    {
        AudioInventory {
            platform: std::env::consts::OS.to_string(),
            wasapi_supported: false,
            default_render: None,
            default_capture: None,
            devices: Vec::new(),
            error: Some("WASAPI is only available on Windows".to_string()),
        }
    }
}

/// Handle to a running background capture (either live WASAPI on Windows or
/// synthetic stream for CI/diagnostics).
pub struct CaptureHandle {
    stop_flag: Arc<AtomicBool>,
    worker: Option<JoinHandle<()>>,
    pub manifest: Option<StreamManifest>,
    pub mode: String,
}

impl CaptureHandle {
    /// Start a synthetic dual-channel stream (works on every OS for E2E tests).
    pub fn start_synthetic(data_root: PathBuf, sample_rate: u32) -> io::Result<Self> {
        let stop_flag = Arc::new(AtomicBool::new(false));
        let stop_bg = Arc::clone(&stop_flag);
        let (tx, rx) = std::sync::mpsc::channel::<io::Result<StreamManifest>>();

        let worker = thread::spawn(move || {
            let mut session = match StreamSession::start(&data_root, sample_rate, Some(sample_rate))
            {
                Ok(s) => s,
                Err(e) => {
                    let _ = tx.send(Err(e));
                    return;
                }
            };
            let samples = ((sample_rate as usize) * 50 / 1000).max(160);
            let mut idx: u64 = 0;
            let mut sent = false;
            while !stop_bg.load(Ordering::Relaxed) {
                let mut s_buf = Vec::with_capacity(samples * 2);
                let mut m_buf = Vec::with_capacity(samples * 2);
                for _ in 0..samples {
                    let t = (idx as f64) / (sample_rate as f64);
                    let sv = ((2.0 * std::f64::consts::PI * 440.0 * t).sin() * 6000.0) as i16;
                    let mv = ((2.0 * std::f64::consts::PI * 660.0 * t).sin() * 4000.0) as i16;
                    s_buf.extend_from_slice(&sv.to_le_bytes());
                    m_buf.extend_from_slice(&mv.to_le_bytes());
                    idx += 1;
                }
                if session.system.write_pcm(&s_buf).is_err() {
                    break;
                }
                if let Some(m) = session.mic.as_mut() {
                    let _ = m.write_pcm(&m_buf);
                }
                if !sent {
                    let res = session.publish_manifest();
                    let ok = res.is_ok();
                    let _ = tx.send(res);
                    if !ok {
                        break;
                    }
                    sent = true;
                }
                thread::sleep(Duration::from_millis(50));
            }
            let _ = session.system.flush();
            if let Some(m) = session.mic.as_mut() {
                let _ = m.flush();
            }
        });

        let manifest = rx
            .recv_timeout(Duration::from_secs(5))
            .map_err(|e| io::Error::new(io::ErrorKind::TimedOut, e.to_string()))??;
        Ok(Self {
            stop_flag,
            worker: Some(worker),
            manifest: Some(manifest),
            mode: "synthetic".to_string(),
        })
    }

    /// Start live WASAPI loopback + microphone capture (Windows only).
    pub fn start_wasapi(data_root: PathBuf, sample_rate: u32) -> io::Result<Self> {
        #[cfg(windows)]
        {
            start_wasapi_win(data_root, sample_rate)
        }
        #[cfg(not(windows))]
        {
            let _ = (data_root, sample_rate);
            Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "WASAPI capture is only supported on Windows",
            ))
        }
    }

    pub fn stop(&mut self) {
        self.stop_flag.store(true, Ordering::Relaxed);
        if let Some(handle) = self.worker.take() {
            let _ = handle.join();
        }
    }
}

impl Drop for CaptureHandle {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(windows)]
fn list_wasapi_devices_win() -> AudioInventory {
    use wasapi::{initialize_mta, DeviceEnumerator, Direction};

    let _ = initialize_mta();
    let enumerator = match DeviceEnumerator::new() {
        Ok(e) => e,
        Err(err) => {
            return AudioInventory {
                platform: "windows".to_string(),
                wasapi_supported: true,
                default_render: None,
                default_capture: None,
                devices: Vec::new(),
                error: Some(format!("DeviceEnumerator::new failed: {err}")),
            };
        }
    };

    let default_render_dev = enumerator.get_default_device(Direction::Render).ok();
    let default_capture_dev = enumerator.get_default_device(Direction::Capture).ok();
    let default_render_id = default_render_dev.as_ref().and_then(|d| d.get_id().ok());
    let default_capture_id = default_capture_dev.as_ref().and_then(|d| d.get_id().ok());
    let default_render = default_render_dev
        .as_ref()
        .and_then(|d| d.get_friendlyname().ok());
    let default_capture = default_capture_dev
        .as_ref()
        .and_then(|d| d.get_friendlyname().ok());

    let mut devices = Vec::new();
    for (dir, dir_label, def_id) in [
        (Direction::Render, "render", default_render_id.as_deref()),
        (Direction::Capture, "capture", default_capture_id.as_deref()),
    ] {
        if let Ok(coll) = enumerator.get_device_collection(dir) {
            for item in &coll {
                if let Ok(dev) = item {
                    let name = dev
                        .get_friendlyname()
                        .unwrap_or_else(|_| "<unknown>".to_string());
                    let state = dev
                        .get_state()
                        .map(|s| format!("{s:?}"))
                        .unwrap_or_else(|_| "unknown".to_string());
                    let dev_id = dev.get_id().ok();
                    let is_default = match (def_id, dev_id.as_deref()) {
                        (Some(a), Some(b)) => a == b,
                        _ => false,
                    };
                    devices.push(AudioDeviceInfo {
                        name,
                        direction: dir_label.to_string(),
                        state,
                        is_default,
                    });
                }
            }
        }
    }

    AudioInventory {
        platform: "windows".to_string(),
        wasapi_supported: true,
        default_render,
        default_capture,
        devices,
        error: None,
    }
}

#[cfg(windows)]
enum PcmConversion {
    PassThrough,
    F32Interleaved { channels: usize },
    I16Interleaved { channels: usize },
}

#[cfg(windows)]
impl PcmConversion {
    fn to_mono_s16le(&self, raw: &[u8]) -> Vec<u8> {
        match *self {
            Self::PassThrough => raw.to_vec(),
            Self::F32Interleaved { channels } => {
                crate::pcm_stream::f32_interleaved_to_mono_s16le(raw, channels)
            }
            Self::I16Interleaved { channels } => {
                crate::pcm_stream::i16_interleaved_to_mono_s16le(raw, channels)
            }
        }
    }
}

#[cfg(windows)]
struct OpenedWasapiStream {
    client: wasapi::AudioClient,
    capture: wasapi::AudioCaptureClient,
    sample_rate: u32,
    conversion: PcmConversion,
}

#[cfg(windows)]
fn open_wasapi_capture(
    dev: &wasapi::Device,
    target_rate: u32,
) -> io::Result<OpenedWasapiStream> {
    use wasapi::{Direction, SampleType, StreamMode, WaveFormat};

    // Preferred path: let WASAPI resample/downmix to mono s16le at target_rate.
    let mut client = dev
        .get_iaudioclient()
        .map_err(|e| io::Error::other(format!("WASAPI audio client: {e}")))?;
    let (def_time, _) = client.get_device_period().unwrap_or((100_000, 100_000));
    let buf_hns = def_time.max(200_000);
    let desired = WaveFormat::new(16, 16, SampleType::Int, target_rate as usize, 1, None);
    let auto_mode = StreamMode::PollingShared {
        autoconvert: true,
        buffer_duration_hns: buf_hns,
    };

    let (sample_rate, conversion) =
        if client
            .initialize_client(&desired, Direction::Capture, auto_mode, None)
            .is_ok()
        {
            (target_rate, PcmConversion::PassThrough)
        } else {
            // Fallback for drivers that reject AUTOCONVERTPCM on loopback: open native mix format.
            client = dev
                .get_iaudioclient()
                .map_err(|e| io::Error::other(format!("WASAPI audio client retry: {e}")))?;
            let mix = client
                .get_mixformat()
                .map_err(|e| io::Error::other(format!("WASAPI get_mixformat: {e}")))?;
            let rate = mix.get_samplespersec();
            let channels = mix.get_nchannels() as usize;
            let bits = mix.get_bitspersample();
            if rate == 0 || channels == 0 {
                return Err(io::Error::other(format!(
                    "Invalid WASAPI mix format: rate={rate}, channels={channels}"
                )));
            }
            let subfmt = mix
                .get_subformat()
                .map_err(|e| io::Error::other(format!("WASAPI mix subformat: {e}")))?;
            let conv = match (subfmt, bits) {
                (SampleType::Float, 32) => PcmConversion::F32Interleaved { channels },
                (SampleType::Int, 16) => PcmConversion::I16Interleaved { channels },
                _ => {
                    return Err(io::Error::other(format!(
                        "Unsupported WASAPI mix format: {subfmt:?} {bits}-bit {channels}ch"
                    )));
                }
            };
            let raw_mode = StreamMode::PollingShared {
                autoconvert: false,
                buffer_duration_hns: buf_hns,
            };
            client
                .initialize_client(&mix, Direction::Capture, raw_mode, None)
                .map_err(|e| io::Error::other(format!("WASAPI native init failed: {e}")))?;
            (rate, conv)
        };

    let capture = client
        .get_audiocaptureclient()
        .map_err(|e| io::Error::other(format!("WASAPI capture client: {e}")))?;

    Ok(OpenedWasapiStream {
        client,
        capture,
        sample_rate,
        conversion,
    })
}

#[cfg(windows)]
fn start_wasapi_win(data_root: PathBuf, sample_rate: u32) -> io::Result<CaptureHandle> {
    use std::collections::VecDeque;
    use wasapi::{initialize_mta, DeviceEnumerator, Direction};

    let stop_flag = Arc::new(AtomicBool::new(false));
    let stop_bg = Arc::clone(&stop_flag);
    let (tx, rx) = std::sync::mpsc::channel::<io::Result<StreamManifest>>();

    let worker = thread::spawn(move || {
        let _ = initialize_mta();
        let enumerator = match DeviceEnumerator::new() {
            Ok(e) => e,
            Err(e) => {
                let _ = tx.send(Err(io::Error::other(format!("WASAPI enumerator: {e}"))));
                return;
            }
        };

        let render_dev = match enumerator.get_default_device(Direction::Render) {
            Ok(d) => d,
            Err(e) => {
                let _ = tx.send(Err(io::Error::other(format!("WASAPI render device: {e}"))));
                return;
            }
        };
        let sys_stream = match open_wasapi_capture(&render_dev, sample_rate) {
            Ok(s) => s,
            Err(e) => {
                let _ = tx.send(Err(e));
                return;
            }
        };

        // Optional microphone stream (graceful degradation if mic is absent).
        let mut mic_stream = enumerator
            .get_default_device(Direction::Capture)
            .ok()
            .and_then(|dev| open_wasapi_capture(&dev, sample_rate).ok());

        let mic_rate = mic_stream.as_ref().map(|m| m.sample_rate);
        let mut session = match StreamSession::start(&data_root, sys_stream.sample_rate, mic_rate) {
            Ok(s) => s,
            Err(e) => {
                let _ = tx.send(Err(e));
                return;
            }
        };

        if let Err(e) = sys_stream.client.start_stream() {
            let _ = tx.send(Err(io::Error::other(format!("WASAPI start_stream: {e}"))));
            return;
        }
        if let Some(ref mic) = mic_stream {
            if mic.client.start_stream().is_err() {
                mic_stream = None;
                session.mic = None;
            }
        }

        let mut sys_q: VecDeque<u8> = VecDeque::with_capacity(65536);
        let mut mic_q: VecDeque<u8> = VecDeque::with_capacity(65536);
        // 20 ms of silence keeps TapStreamCapture alive when loopback is silent.
        let sys_silence = vec![0u8; ((sys_stream.sample_rate as usize) * 20 / 1000).max(160) * 2];
        let mic_silence = mic_stream
            .as_ref()
            .map(|m| vec![0u8; ((m.sample_rate as usize) * 20 / 1000).max(160) * 2]);
        let mut published = false;

        while !stop_bg.load(Ordering::Relaxed) {
            let _ = sys_stream.capture.read_from_device_to_deque(&mut sys_q);
            if sys_q.is_empty() {
                if session.system.write_pcm(&sys_silence).is_err() {
                    break;
                }
            } else {
                let raw: Vec<u8> = sys_q.drain(..).collect();
                let pcm = sys_stream.conversion.to_mono_s16le(&raw);
                if session.system.write_pcm(&pcm).is_err() {
                    break;
                }
            }

            if let (Some(ref mic), Some(ref mut mic_sink), Some(ref m_sil)) =
                (&mic_stream, session.mic.as_mut(), &mic_silence)
            {
                let _ = mic.capture.read_from_device_to_deque(&mut mic_q);
                if mic_q.is_empty() {
                    let _ = mic_sink.write_pcm(m_sil);
                } else {
                    let raw: Vec<u8> = mic_q.drain(..).collect();
                    let pcm = mic.conversion.to_mono_s16le(&raw);
                    let _ = mic_sink.write_pcm(&pcm);
                }
            }

            if !published && session.system.bytes_written() > 0 {
                let res = session.publish_manifest();
                let ok = res.is_ok();
                let _ = tx.send(res);
                if !ok {
                    break;
                }
                published = true;
            }
            thread::sleep(Duration::from_millis(20));
        }

        let _ = sys_stream.client.stop_stream();
        if let Some(mic) = mic_stream {
            let _ = mic.client.stop_stream();
        }
        let _ = session.system.flush();
        if let Some(m) = session.mic.as_mut() {
            let _ = m.flush();
        }
    });

    let manifest = rx
        .recv_timeout(Duration::from_secs(5))
        .map_err(|e| io::Error::new(io::ErrorKind::TimedOut, e.to_string()))??;
    Ok(CaptureHandle {
        stop_flag,
        worker: Some(worker),
        manifest: Some(manifest),
        mode: "wasapi".to_string(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn list_audio_devices_never_panics() {
        let inv = list_audio_devices();
        assert!(!inv.platform.is_empty());
        if cfg!(windows) {
            assert!(inv.wasapi_supported);
        } else {
            assert!(!inv.wasapi_supported);
        }
    }

    #[test]
    fn synthetic_capture_handle_starts_publishes_and_stops() {
        let tmp = tempfile::tempdir().unwrap();
        let mut cap = CaptureHandle::start_synthetic(tmp.path().to_path_buf(), 16000).unwrap();
        assert_eq!(cap.mode, "synthetic");
        assert!(cap.manifest.is_some());
        assert!(tmp.path().join("data").join("sck_stream.json").exists());
        cap.stop();
    }
}
