import { app, BrowserWindow, ipcMain, dialog, shell } from 'electron';
import path from 'path';
import { fileURLToPath } from 'url';
import { spawn, exec, execFile } from 'child_process';
import fs from 'fs';
import crypto from 'crypto';
import zlib from 'zlib';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

function crc32Buffer(buf) {
  let crc = -1;
  for (let i = 0; i < buf.length; i++) {
    crc ^= buf[i];
    for (let j = 0; j < 8; j++) {
      crc = (crc >>> 1) ^ (crc & 1 ? 0xEDB88320 : 0);
    }
  }
  return (crc ^ -1) >>> 0;
}

function createZipBuffer(files) {
  const localHeaders = [];
  const centralHeaders = [];
  let offset = 0;

  for (const file of files) {
    const nameBuf = Buffer.from(file.name, 'utf8');
    const contentBuf = Buffer.isBuffer(file.content) ? file.content : Buffer.from(file.content, 'utf8');
    const uncompressedSize = contentBuf.length;
    const crc = crc32Buffer(contentBuf);
    const compressedBuf = zlib.deflateRawSync(contentBuf);
    const compressedSize = compressedBuf.length;

    const lh = Buffer.alloc(30 + nameBuf.length);
    lh.writeUInt32LE(0x04034b50, 0);
    lh.writeUInt16LE(20, 4);
    lh.writeUInt16LE(0x0800, 6);
    lh.writeUInt16LE(8, 8);
    lh.writeUInt16LE(0, 10);
    lh.writeUInt16LE(0, 12);
    lh.writeUInt32LE(crc, 14);
    lh.writeUInt32LE(compressedSize, 18);
    lh.writeUInt32LE(uncompressedSize, 22);
    lh.writeUInt16LE(nameBuf.length, 26);
    lh.writeUInt16LE(0, 28);
    nameBuf.copy(lh, 30);

    localHeaders.push(lh, compressedBuf);

    const cd = Buffer.alloc(46 + nameBuf.length);
    cd.writeUInt32LE(0x02014b50, 0);
    cd.writeUInt16LE(20, 4);
    cd.writeUInt16LE(20, 6);
    cd.writeUInt16LE(0x0800, 8);
    cd.writeUInt16LE(8, 10);
    cd.writeUInt16LE(0, 12);
    cd.writeUInt16LE(0, 14);
    cd.writeUInt32LE(crc, 16);
    cd.writeUInt32LE(compressedSize, 20);
    cd.writeUInt32LE(uncompressedSize, 24);
    cd.writeUInt16LE(nameBuf.length, 28);
    cd.writeUInt16LE(0, 30);
    cd.writeUInt16LE(0, 32);
    cd.writeUInt16LE(0, 34);
    cd.writeUInt16LE(0, 36);
    cd.writeUInt32LE(0, 38);
    cd.writeUInt32LE(offset, 42);
    nameBuf.copy(cd, 46);

    centralHeaders.push(cd);
    offset += lh.length + compressedSize;
  }

  const cdOffset = offset;
  let cdSize = 0;
  for (const cd of centralHeaders) cdSize += cd.length;

  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(0, 4);
  eocd.writeUInt16LE(0, 6);
  eocd.writeUInt16LE(files.length, 8);
  eocd.writeUInt16LE(files.length, 10);
  eocd.writeUInt32LE(cdSize, 12);
  eocd.writeUInt32LE(cdOffset, 16);
  eocd.writeUInt16LE(0, 20);

  return Buffer.concat([...localHeaders, ...centralHeaders, eocd]);
}

let logFile = path.join(__dirname, '../../debug_electron.log');
function getLogFile() {
  try {
    if (app && app.isPackaged) {
      return path.join(app.getPath('userData'), 'debug_electron.log');
    }
  } catch (e) {}
  return logFile;
}

function logMsg(msg) {
  try {
    fs.appendFileSync(getLogFile(), `[${new Date().toISOString()}] ${msg}\n`);
  } catch (e) {}
}

logMsg('Electron main process started. PID: ' + process.pid);

process.on('uncaughtException', (err) => {
  logMsg('UNCAUGHT EXCEPTION: ' + (err?.stack || err));
});
process.on('unhandledRejection', (reason) => {
  logMsg('UNHANDLED REJECTION: ' + (reason?.stack || reason));
});

app.commandLine.appendSwitch('enable-features', 'PlatformHEVCDecoderSupport');
app.commandLine.appendSwitch('enable-gpu-rasterization');
app.commandLine.appendSwitch('enable-zero-copy');
app.commandLine.appendSwitch('ignore-gpu-blocklist');
app.commandLine.appendSwitch('disable-gpu-sandbox');

let mainWindow = null;
let activePythonProcess = null;

function resolveCacheDir() {
  let base = process.env.AUTOCUT_CACHE_DIR;
  if (!base) {
    if (process.env.XDG_CACHE_HOME) {
      base = path.join(process.env.XDG_CACHE_HOME, 'autocut');
    } else if (fs.existsSync('D:\\cache')) {
      base = 'D:\\cache\\autocut';
    } else {
      base = path.join(app.getPath('temp'), 'autocut_cache');
    }
  }
  try {
    fs.mkdirSync(base, { recursive: true });
    fs.mkdirSync(path.join(base, 'temp'), { recursive: true });
  } catch (e) {}
  return base;
}

function safeSend(channel, payload) {
  try {
    if (mainWindow && !mainWindow.isDestroyed() && mainWindow.webContents && !mainWindow.webContents.isDestroyed()) {
      mainWindow.webContents.send(channel, payload);
    }
  } catch (e) {}
}

function getBackendConfig() {
  const isPackaged = app.isPackaged;
  let pythonExe = 'python';
  let scriptPath = path.join(__dirname, '../backend/main.py');
  let ffmpegDir = '';
  let modelsDir = '';

  if (isPackaged) {
    const resPath = process.resourcesPath;
    const bundledPython = path.join(resPath, 'python_runtime', 'python.exe');
    if (fs.existsSync(bundledPython)) {
      pythonExe = bundledPython;
    }
    const bundledScript = path.join(resPath, 'src', 'backend', 'main.py');
    if (fs.existsSync(bundledScript)) {
      scriptPath = bundledScript;
    }
    const bundledBin = path.join(resPath, 'bin');
    if (fs.existsSync(bundledBin)) {
      ffmpegDir = bundledBin;
    }
    const bundledModels = path.join(resPath, 'models');
    if (fs.existsSync(bundledModels)) {
      modelsDir = bundledModels;
    }
  } else {
    // Development fallback
    const localPython = path.join(__dirname, '../../python_runtime/python.exe');
    if (fs.existsSync(localPython)) {
      pythonExe = localPython;
    }
    const localBin = path.join(__dirname, '../../bin');
    if (fs.existsSync(localBin)) {
      ffmpegDir = localBin;
    }
    const localModels = path.join(__dirname, '../../models');
    if (fs.existsSync(localModels)) {
      modelsDir = localModels;
    }
  }

  const cacheDir = resolveCacheDir();
  const env = { ...process.env, PYTHONIOENCODING: 'utf-8', AUTOCUT_CACHE_DIR: cacheDir };
  if (ffmpegDir) {
    env.FFMPEG_BIN = ffmpegDir;
    env.PATH = `${ffmpegDir}${path.delimiter}${env.PATH || ''}`;
  }
  if (modelsDir) {
    env.MODELS_DIR = modelsDir;
  }

  logMsg(`[BackendConfig] isPackaged=${isPackaged}, python=${pythonExe}, script=${scriptPath}, ffmpeg=${ffmpegDir}, models=${modelsDir}, cache=${cacheDir}`);
  return { pythonExe, scriptPath, ffmpegDir, modelsDir, cacheDir, env };
}

function createWindow() {
  const candidateIcons = [
    path.join(__dirname, '../../public/icon.ico'),
    path.join(__dirname, '../../dist/icon.ico'),
    path.join(process.resourcesPath || '', 'icon.ico'),
    path.join(__dirname, '../../public/icon.png'),
    path.join(__dirname, '../../dist/icon.png'),
  ];
  let appIcon = candidateIcons.find(p => fs.existsSync(p));

  mainWindow = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 1024,
    minHeight: 700,
    title: "Auto Cut Video AI v0.3.6-peta",
    icon: appIcon,
    frame: true, // Giữ lại frame chuẩn Windows
    center: true,
    show: true,
    backgroundColor: '#0f0f13', // Tránh hiện tượng nháy trắng khi load
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: false, // Cho phép load local video files
    },
  });

  // Tắt menu bar mặc định để app trông hiện đại, gọn gàng hơn
  mainWindow.setMenuBarVisibility(false);

  // Đảm bảo cửa sổ được hiển thị và đưa lên trên cùng
  mainWindow.center();
  mainWindow.show();
  mainWindow.focus();
  mainWindow.setAlwaysOnTop(true, 'floating');
  setTimeout(() => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.setAlwaysOnTop(false);
      mainWindow.focus();
    }
  }, 1000);

  mainWindow.webContents.on('console-message', (event, level, message, line, sourceId) => {
    logMsg(`[Renderer] [level=${level}] ${message} (${sourceId}:${line})`);
  });

  // Load URL tùy môi trường (development hay production)
  mainWindow.webContents.on('did-finish-load', () => {
    logMsg('[Electron] Page finished loading successfully! URL: ' + mainWindow.webContents.getURL());
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
      mainWindow.focus();
      logMsg('[Electron] Window bounds: ' + JSON.stringify(mainWindow.getBounds()) + ' visible=' + mainWindow.isVisible());
    }
  });
  mainWindow.webContents.on('did-fail-load', (event, errorCode, errorDescription) => {
    logMsg(`[Electron] Dev server not reachable (${errorCode}: ${errorDescription}), falling back to dist/index.html`);
    setTimeout(() => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.loadFile(path.join(__dirname, '../../dist/index.html'));
      }
    }, 500);
  });
  mainWindow.webContents.on('render-process-gone', (event, details) => {
    logMsg(`[Electron] Render process gone: reason=${details.reason}, exitCode=${details.exitCode}`);
  });

  const distPath = path.join(__dirname, '../../dist/index.html');
  const isExplicitDev = !app.isPackaged && process.env.NODE_ENV === 'development';

  if (isExplicitDev) {
    logMsg('[Electron] Loading dev server: http://localhost:5173');
    mainWindow.loadURL('http://localhost:5173');
  } else if (fs.existsSync(distPath)) {
    logMsg('[Electron] Loading local bundle: ' + distPath);
    mainWindow.loadFile(distPath);
  } else {
    logMsg('[Electron] distPath not found, attempting dev server');
    mainWindow.loadURL('http://localhost:5173');
  }

  mainWindow.on('close', (e) => {
    logMsg('[Electron] mainWindow received close event');
  });

  mainWindow.on('closed', () => {
    logMsg('[Electron] mainWindow closed event fired');
    mainWindow = null;
    killActivePythonProcess();
  });
}

function killActivePythonProcess() {
  if (activePythonProcess) {
    const proc = activePythonProcess;
    activePythonProcess = null;
    try {
      if (process.platform === 'win32' && proc.pid) {
        execFile('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { windowsHide: true }, () => {});
      }
      proc.kill('SIGINT');
      logMsg('Killed active Python backend process tree (PID: ' + proc.pid + ').');
    } catch (e) {
      logMsg('Failed to kill Python process: ' + e);
    }
  }
}

app.whenReady().then(() => {
  logMsg('[Electron] app.whenReady fired');
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  logMsg('[Electron] app window-all-closed fired');
  killActivePythonProcess();
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

app.on('will-quit', () => {
  logMsg('[Electron] app will-quit fired');
});
app.on('quit', (e, code) => {
  logMsg('[Electron] app quit fired with code ' + code);
});

// --- IPC IPC IPC ---

// 1. Chọn video hoặc audio đầu vào (hỗ trợ chọn 1 hoặc nhiều file cùng lúc)
ipcMain.handle('select-video', async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    title: "Chọn một hoặc nhiều file Video / Audio cần xử lý",
    filters: [
      { name: "Tất cả file Media", extensions: ["mp4", "mov", "mkv", "avi", "webm", "m4v", "mp3", "wav", "m4a", "flac", "aac", "ogg", "wma"] },
      { name: "File Video", extensions: ["mp4", "mov", "mkv", "avi", "webm", "m4v"] },
      { name: "File Audio", extensions: ["mp3", "wav", "m4a", "flac", "aac", "ogg", "wma"] }
    ],
    properties: ['openFile', 'multiSelections']
  });

  if (result.canceled || result.filePaths.length === 0) {
    return null;
  }

  const items = [];
  for (const fp of result.filePaths) {
    try {
      const stats = fs.statSync(fp);
      items.push({
        path: fp,
        name: path.basename(fp),
        size: stats.size
      });
    } catch (_) {}
  }
  if (items.length === 0) return null;
  return { ...items[0], items };
});

// 1.1. Phân giải danh sách file & thư mục kéo-thả vào ứng dụng
ipcMain.handle('resolve-dropped-paths', async (event, payload = {}) => {
  const rawPaths = Array.isArray(payload.paths) ? payload.paths : [];
  const mode = payload.mode || 'media';
  const videoExts = new Set(['.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v']);
  const audioExts = new Set(['.mp3', '.wav', '.m4a', '.flac', '.aac', '.ogg', '.wma']);
  const allowed = mode === 'broll' ? videoExts : new Set([...videoExts, ...audioExts]);

  const results = [];
  const seen = new Set();

  const addFileIfAllowed = (fp) => {
    try {
      const resolved = path.resolve(fp);
      const norm = resolved.toLowerCase();
      if (seen.has(norm)) return;
      const st = fs.statSync(resolved);
      if (!st.isFile()) return;
      const ext = path.extname(resolved).toLowerCase();
      if (!allowed.has(ext)) return;
      seen.add(norm);
      results.push({
        path: resolved,
        name: path.basename(resolved),
        size: st.size
      });
    } catch (_) {}
  };

  const scanDir = (dirPath, depth) => {
    try {
      const entries = fs.readdirSync(dirPath, { withFileTypes: true })
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }));
      for (const ent of entries) {
        const full = path.join(dirPath, ent.name);
        if (ent.isFile()) {
          addFileIfAllowed(full);
        } else if (ent.isDirectory() && depth < 1) {
          scanDir(full, depth + 1);
        }
      }
    } catch (_) {}
  };

  for (const p of rawPaths) {
    if (!p || typeof p !== 'string') continue;
    try {
      const st = fs.statSync(p);
      if (st.isFile()) {
        addFileIfAllowed(p);
      } else if (st.isDirectory()) {
        scanDir(p, 0);
      }
    } catch (_) {}
  }

  return results;
});

// 2. Chọn đường dẫn lưu file kết quả (Video hoặc Audio)
ipcMain.handle('select-output', async (event, defaultName) => {
  const ext = path.extname(defaultName) || '.mp4';
  const nameWithoutExt = path.basename(defaultName, ext);

  const result = await dialog.showSaveDialog(mainWindow, {
    title: "Lưu file kết quả",
    defaultPath: path.join(app.getPath('downloads'), `${nameWithoutExt}_autocut${ext}`),
    filters: [
      { name: "Tự động theo định dạng gốc", extensions: [ext.replace('.', '')] },
      { name: "MP4 Video", extensions: ["mp4"] },
      { name: "MP3 Audio", extensions: ["mp3"] },
      { name: "WAV Audio", extensions: ["wav"] },
      { name: "M4A Audio", extensions: ["m4a"] },
      { name: "AAC Audio", extensions: ["aac"] },
      { name: "MOV Video", extensions: ["mov"] },
      { name: "MKV Video", extensions: ["mkv"] }
    ]
  });

  if (result.canceled || !result.filePath) {
    return null;
  }
  return result.filePath;
});

// 2.5. Xuất và lưu file phụ đề SRT
ipcMain.handle('export-srt', async (event, { srtContent, defaultName }) => {
  const nameWithoutExt = defaultName ? path.basename(defaultName, path.extname(defaultName)) : 'subtitles';

  const result = await dialog.showSaveDialog(mainWindow, {
    title: "Lưu file Phụ Đề (.srt)",
    defaultPath: path.join(app.getPath('downloads'), `${nameWithoutExt}.srt`),
    filters: [
      { name: "File Phụ Đề SRT (*.srt)", extensions: ["srt"] }
    ]
  });

  if (result.canceled || !result.filePath) {
    return null;
  }

  try {
    fs.writeFileSync(result.filePath, srtContent, 'utf-8');
    return result.filePath;
  } catch (e) {
    throw new Error(`Lỗi khi ghi file SRT: ${e.message}`);
  }
});

// 2.6. Xuất và lưu ảnh Thumbnail (.png)
ipcMain.handle('export-thumbnail-image', async (event, { dataUrl, defaultName }) => {
  const nameWithoutExt = defaultName ? path.basename(defaultName, path.extname(defaultName)) : 'thumbnail';

  const result = await dialog.showSaveDialog(mainWindow, {
    title: "Lưu ảnh Thumbnail (.png)",
    defaultPath: path.join(app.getPath('downloads'), `${nameWithoutExt}_thumb.png`),
    filters: [
      { name: "Ảnh PNG (*.png)", extensions: ["png"] }
    ]
  });

  if (result.canceled || !result.filePath) {
    return null;
  }

  try {
    const base64Data = dataUrl.replace(/^data:image\/\w+;base64,/, '');
    fs.writeFileSync(result.filePath, Buffer.from(base64Data, 'base64'));
    return result.filePath;
  } catch (e) {
    throw new Error(`Lỗi khi lưu ảnh thumbnail: ${e.message}`);
  }
});

function mapTimeToSequence(timeSec, keepSegments) {
  if (!keepSegments || keepSegments.length === 0) return timeSec;
  let seqSec = 0;
  for (const seg of keepSegments) {
    if (timeSec >= seg.start && timeSec <= seg.end) {
      return seqSec + (timeSec - seg.start);
    } else if (timeSec < seg.start) {
      return seqSec;
    }
    seqSec += (seg.end - seg.start);
  }
  return seqSec;
}

// 2.6.0. Hộp thoại chọn nơi lưu file dùng chung
ipcMain.handle('show-save-dialog', async (event, opts = {}) => {
  let defaultPath = opts.defaultPath || path.join(app.getPath('downloads'), 'output.mp4');
  if (defaultPath && !path.isAbsolute(defaultPath)) {
    defaultPath = path.join(app.getPath('downloads'), defaultPath);
  }
  const result = await dialog.showSaveDialog(mainWindow, {
    title: opts.title || 'Lưu file',
    defaultPath,
    filters: opts.filters || [{ name: 'All Files', extensions: ['*'] }]
  });
  if (result.canceled || !result.filePath) {
    return null;
  }
  return result.filePath;
});

// 2.6.1. Xuất Timeline sang Adobe Premiere Pro / DaVinci Resolve (.xml) qua Python NLE Exporter
ipcMain.handle('export-premiere-xml', async (event, payload = {}) => {
  const videoPath = payload.videoPath || payload.inputPath;
  const metadata = payload.metadata || {};
  const keepSegments = payload.keepSegments || [];
  const defaultName = payload.defaultName || (videoPath ? path.basename(videoPath) : 'sequence');
  const brollSegments = payload.brollSegments || payload.brollPlacements || [];
  const brollClips = payload.brollClips || [];
  const isCutPreview = payload.isCutPreview !== false;

  const nameWithoutExt = defaultName ? path.basename(defaultName, path.extname(defaultName)) : 'sequence';
  let filePath = payload.outputPath;
  if (!filePath) {
    const result = await dialog.showSaveDialog(mainWindow, {
      title: "Xuất Dự Án Premiere / DaVinci Resolve (.xml)",
      defaultPath: path.join(app.getPath('downloads'), `${nameWithoutExt}_premiere.xml`),
      filters: [
        { name: "Final Cut Pro 7 / Premiere XML (*.xml)", extensions: ["xml"] }
      ]
    });
    if (result.canceled || !result.filePath) return null;
    filePath = result.filePath;
  }

  try {
    const res = await runPythonExport('export_premiere_xml', ['--output', filePath], {
      videoPath,
      metadata,
      keep_segments: keepSegments,
      output_path: filePath,
      broll_segments: brollSegments,
      broll_clips: brollClips,
      is_cut_preview: isCutPreview
    });
    return { outputPath: res.output_path || filePath };
  } catch (err) {
    throw new Error(`Lỗi khi tạo file Premiere XML: ${err.message}`);
  }
});

// 2.6.1b. Xuất Video Final kèm B-Roll (Multi-track overlay render via FFmpeg)
ipcMain.handle('export-video-with-broll', async (event, payload = {}) => {
  killActivePythonProcess();

  const videoPath = payload.inputPath || payload.videoPath;
  const outputPath = payload.outputPath;
  const brollPlacements = payload.brollPlacements || [];
  let keepSegments = payload.keepSegments || [];

  if (!videoPath || !outputPath) {
    throw new Error('Thiếu đường dẫn video đầu vào hoặc đầu ra.');
  }

  if (!keepSegments || keepSegments.length === 0) {
    let dur = 100.0;
    try {
      const { pythonExe, scriptPath, env } = getBackendConfig();
      const probed = await new Promise((resolve) => {
        execFile(pythonExe, [scriptPath, '--action', 'probe', '--input', videoPath], { env, windowsHide: true }, (err, stdout) => {
          if (!err && stdout) {
            for (const line of stdout.trim().split('\n')) {
              if (line.trim().startsWith('{')) {
                try {
                  const obj = JSON.parse(line.trim());
                  if (obj.type === 'result' && obj.metadata?.duration) {
                    resolve(Number(obj.metadata.duration));
                    return;
                  }
                } catch (_) {}
              }
            }
          }
          resolve(null);
        });
      });
      if (probed && probed > 0) dur = probed;
    } catch (_) {}
    keepSegments = [{ start: 0, end: dur }];
  }

  const procSettings = {
    ...(payload.settings || {}),
    burn_only: false,
    broll_segments: brollPlacements,
    mute_broll: payload.muteBroll !== false,
    subtitle_settings: payload.subtitleSettings || {},
    words: payload.words || []
  };

  return new Promise((resolve, reject) => {
    const { pythonExe, scriptPath, cacheDir, env } = getBackendConfig();
    const uid = `${Date.now()}_${Math.random().toString(36).substring(2, 8)}`;
    const settingsPath = path.join(cacheDir, 'temp', `autocut_broll_settings_${uid}.json`);
    const cutsPath = path.join(cacheDir, 'temp', `autocut_broll_cuts_${uid}.json`);

    const cleanup = () => {
      try { fs.unlinkSync(settingsPath); } catch (_) {}
      try { fs.unlinkSync(cutsPath); } catch (_) {}
    };

    fs.writeFileSync(settingsPath, JSON.stringify(procSettings, null, 2), 'utf-8');
    fs.writeFileSync(cutsPath, JSON.stringify(keepSegments, null, 2), 'utf-8');

    const child = spawn(pythonExe, [
      scriptPath,
      '--action', 'process',
      '--input', videoPath,
      '--output', outputPath,
      '--cuts', cutsPath,
      '--settings', settingsPath
    ], { env });

    activePythonProcess = child;
    let buffer = '';

    child.stdout.on('data', (data) => {
      buffer += data.toString();
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const p = JSON.parse(line);
          if (p.type === 'progress') {
            safeSend('processing-progress', { percent: p.percent, message: p.message });
          } else if (p.type === 'error') {
            cleanup();
            activePythonProcess = null;
            reject(new Error(p.message));
          }
        } catch (_) {
          safeSend('processing-raw-log', line);
        }
      }
    });

    child.stderr.on('data', (data) => {
      safeSend('processing-raw-log', data.toString());
    });

    child.on('close', (code) => {
      activePythonProcess = null;
      cleanup();
      if (code === 0) {
        resolve({ outputPath });
      } else {
        reject(new Error(`Tiến trình xuất video B-Roll thoát với mã lỗi: ${code}`));
      }
    });

    child.on('error', (err) => {
      activePythonProcess = null;
      cleanup();
      reject(err);
    });
  });
});

// Helper thực thi CLI python cho export dự án NLE
function runPythonExport(action, args = [], payload = null) {
  return new Promise((resolve, reject) => {
    const { pythonExe, scriptPath, cacheDir, env } = getBackendConfig();
    let settingsPath = null;
    const cmdArgs = [scriptPath, '--action', action, ...args];

    if (payload) {
      settingsPath = path.join(cacheDir, 'temp', `autocut_export_${action}_${Date.now()}_${Math.random().toString(36).substring(7)}.json`);
      fs.writeFileSync(settingsPath, JSON.stringify(payload, null, 2), 'utf-8');
      cmdArgs.push('--settings', settingsPath);
    }

    const child = spawn(pythonExe, cmdArgs, { env });
    let stdoutData = '';
    let stderrData = '';

    child.stdout.on('data', (d) => {
      stdoutData += d.toString();
    });
    child.stderr.on('data', (d) => {
      stderrData += d.toString();
    });

    child.on('close', (code) => {
      if (settingsPath) {
        try { fs.unlinkSync(settingsPath); } catch (_) {}
      }
      if (code === 0) {
        const lines = stdoutData.trim().split('\n');
        for (const line of lines) {
          const trimmed = line.trim();
          if (trimmed.startsWith('{')) {
            try {
              const res = JSON.parse(trimmed);
              if (res.type === 'result') {
                resolve(res);
                return;
              } else if (res.type === 'error') {
                reject(new Error(res.message || 'Lỗi từ Python backend'));
                return;
              }
            } catch (_) {}
          }
        }
      }
      reject(new Error(stderrData || `Tiến trình xuất dự án thất bại (mã lỗi ${code})`));
    });

    child.on('error', (err) => {
      if (settingsPath) {
        try { fs.unlinkSync(settingsPath); } catch (_) {}
      }
      reject(err);
    });
  });
}

// 2.6.1.1. Phát hiện năng lực tăng tốc phần cứng AI (NPU, DirectML, CUDA, CPU)
ipcMain.handle('detect-ai-hardware', async () => {
  try {
    const res = await runPythonExport('detect_ai_hardware', [], {});
    return res.hardware_info;
  } catch (err) {
    console.error("detect_ai_hardware error:", err);
    return null;
  }
});

// 2.6.1.2. Sinh file Video Proxy siêu nhẹ xem trước mượt mà cho video 4K
ipcMain.handle('generate-proxy', async (event, videoPath) => {
  try {
    const res = await runPythonExport('generate_proxy', ['--input', videoPath], { videoPath });
    return res.proxy_path;
  } catch (err) {
    console.error("generate_proxy error:", err);
    return null;
  }
});

// 2.6.1.3. Sinh chuỗi ảnh Filmstrip Thumbnails cho Timeline
ipcMain.handle('generate-filmstrip', async (event, videoPath) => {
  try {
    const res = await runPythonExport('generate_filmstrip', ['--input', videoPath], { videoPath, interval_sec: 1.0 });
    return res.filmstrip;
  } catch (err) {
    console.error("generate_filmstrip error:", err);
    return null;
  }
});

// 2.6.2. Xuất Dự Án CapCut Desktop (draft_content.json + timeline_layout.json + draft_cover.jpg)
ipcMain.handle('export-capcut-draft', async (event, payload = {}) => {
  try {
    const videoPath = payload.videoPath || payload.inputPath;
    const metadata = payload.metadata || {};
    const keepSegments = payload.keepSegments || [];
    const defaultName = payload.defaultName || (videoPath ? path.basename(videoPath) : 'AutoCut_Project');
    const brollSegments = payload.brollSegments || payload.brollPlacements || [];
    const words = payload.words || [];

    const brollClips = payload.brollClips || [];
    const isCutPreview = payload.isCutPreview !== false;

    const res = await runPythonExport('export_capcut', [], {
      videoPath,
      metadata,
      keep_segments: keepSegments,
      project_name: defaultName,
      broll_segments: brollSegments,
      broll_clips: brollClips,
      is_cut_preview: isCutPreview,
      words
    });

    const draftFolder = res.draft_path || res.draft_folder;
    return {
      projectName: res.project_name || path.basename(draftFolder),
      draftPath: draftFolder,
      draftFolder: draftFolder
    };
  } catch (err) {
    console.error('Lỗi khi tạo dự án CapCut:', err);
    throw new Error(`Lỗi khi tạo dự án CapCut: ${err.message}`);
  }
});

// 2.6.3. Xuất Dự Án Wondershare Filmora (.wfp)
ipcMain.handle('export-filmora-project', async (event, payload = {}) => {
  const videoPath = payload.videoPath || payload.inputPath;
  const metadata = payload.metadata || {};
  const keepSegments = payload.keepSegments || [];
  const defaultName = payload.defaultName || (videoPath ? path.basename(videoPath) : 'AutoCut_Project');
  const brollSegments = payload.brollSegments || payload.brollPlacements || [];

  const nameWithoutExt = defaultName ? path.basename(defaultName, path.extname(defaultName)) : 'AutoCut_Project';
  const cleanName = nameWithoutExt.replace(/[^\w\s-]/g, '').trim() || 'AutoCut_Project';

  const result = await dialog.showSaveDialog(mainWindow, {
    title: 'Xuất Dự Án Wondershare Filmora (.wfp)',
    defaultPath: path.join(app.getPath('downloads'), `${cleanName}.wfp`),
    filters: [
      { name: 'Wondershare Filmora Project (*.wfp)', extensions: ['wfp'] }
    ]
  });
  if (result.canceled || !result.filePath) return null;

  try {
    const wfpFilePath = result.filePath;
    const brollClips = payload.brollClips || [];
    const isCutPreview = payload.isCutPreview !== false;

    const res = await runPythonExport('export_filmora', ['--output', wfpFilePath], {
      videoPath,
      metadata,
      keep_segments: keepSegments,
      output_path: wfpFilePath,
      broll_segments: brollSegments,
      broll_clips: brollClips,
      is_cut_preview: isCutPreview
    });

    return res.wfp_path || wfpFilePath;
  } catch (err) {
    console.error('Lỗi khi tạo dự án Filmora (.wfp):', err);
    throw new Error(`Lỗi khi tạo dự án Filmora (.wfp): ${err.message}`);
  }
});

// 2.6.3b. Xuất file CMX 3600 EDL (*.edl)
ipcMain.handle('export-edl', async (event, { videoPath, metadata, keepSegments, defaultName, isCutPreview = true } = {}) => {
  const nameWithoutExt = defaultName ? path.basename(defaultName, path.extname(defaultName)) : 'sequence';
  const result = await dialog.showSaveDialog(mainWindow, {
    title: "Lưu file EDL CMX 3600 (*.edl)",
    defaultPath: path.join(app.getPath('downloads'), `${nameWithoutExt}.edl`),
    filters: [
      { name: "Edit Decision List (*.edl)", extensions: ["edl"] }
    ]
  });
  if (result.canceled || !result.filePath) return null;

  try {
    const fps = Math.round(Number(metadata?.fps) || 30);
    const durSec = Number(metadata?.duration) || (keepSegments && keepSegments.length > 0 ? Math.max(...keepSegments.map(s => s.end)) : 100);
    const activeSegments = (!isCutPreview || !keepSegments || keepSegments.length === 0)
      ? [{ start: 0, end: durSec }]
      : keepSegments;
    const fileName = path.basename(videoPath);
    const toTc = (sec) => {
      const totalFrames = Math.round(sec * fps);
      const h = Math.floor(totalFrames / (3600 * fps));
      const m = Math.floor((totalFrames % (3600 * fps)) / (60 * fps));
      const s = Math.floor((totalFrames % (60 * fps)) / fps);
      const f = totalFrames % fps;
      return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}:${String(f).padStart(2,'0')}`;
    };

    const lines = [
      `TITLE: AutoCut_${nameWithoutExt}`,
      "FCM: NON-DROP FRAME",
      ""
    ];

    let totalRecSec = 0;
    activeSegments.forEach((seg, idx) => {
      const dur = seg.end - seg.start;
      const srcIn = toTc(seg.start);
      const srcOut = toTc(seg.end);
      const recIn = toTc(totalRecSec);
      totalRecSec += dur;
      const recOut = toTc(totalRecSec);
      const evNum = String(idx + 1).padStart(3, '0');
      lines.push(`${evNum}  AX       AA/V  C        ${srcIn} ${srcOut} ${recIn} ${recOut}`);
      lines.push(`* FROM CLIP NAME: ${fileName}`);
      lines.push("");
    });

    fs.writeFileSync(result.filePath, lines.join('\n'), 'utf-8');
    return result.filePath;
  } catch (err) {
    throw new Error(`Lỗi khi tạo file EDL: ${err.message}`);
  }
});

// 2.7. Quét toàn bộ phông chữ hệ thống Windows
let cachedSystemFonts = null;

ipcMain.handle('get-system-fonts', async () => {
  if (cachedSystemFonts && cachedSystemFonts.length > 0) {
    return cachedSystemFonts;
  }

  const fontSet = new Set();
  const regKeys = [
    'HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Fonts',
    'HKCU\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Fonts'
  ];

  for (const regKey of regKeys) {
    try {
      const output = await new Promise((resolve) => {
        exec(`reg query "${regKey}"`, { encoding: 'utf8', maxBuffer: 10 * 1024 * 1024 }, (err, stdout) => {
          if (err) resolve('');
          else resolve(stdout || '');
        });
      });

      const lines = output.split(/\r?\n/);
      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed || !trimmed.includes('REG_SZ')) continue;

        const parts = trimmed.split(/\s+REG_SZ\s+/i);
        if (parts.length >= 2) {
          const fontFile = parts[1].trim();
          // Bỏ qua các font bitmap màn hình cũ (.fon) không hỗ trợ web/ffmpeg
          if (fontFile.toLowerCase().endsWith('.fon')) continue;

          let rawName = parts[0].trim();
          // Loại bỏ phần đuôi loại font: (TrueType), (OpenType), etc.
          let cleanName = rawName.replace(/\s*\((TrueType|OpenType|All res|\d+)\)\s*$/i, '').trim();

          // Tách nếu tên chứa nhiều font kết hợp bằng " & "
          if (cleanName.includes(' & ')) {
            cleanName.split(' & ').forEach(sub => {
              const s = sub.trim();
              if (s) fontSet.add(s);
            });
          } else {
            if (cleanName) fontSet.add(cleanName);
          }
        }
      }
    } catch (e) {
      logMsg('Error querying system fonts: ' + e);
    }
  }

  cachedSystemFonts = Array.from(fontSet).sort((a, b) => a.localeCompare(b));
  logMsg(`Discovered ${cachedSystemFonts.length} system fonts.`);
  return cachedSystemFonts;
});

// 2.8. Chọn file phông chữ bên ngoài (.ttf, .otf, .woff, .woff2)
ipcMain.handle('select-font-file', async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    title: 'Chọn file Phông Chữ (.ttf, .otf, .woff, .woff2)',
    filters: [
      { name: 'Phông Chữ (*.ttf, *.otf, *.woff, *.woff2)', extensions: ['ttf', 'otf', 'woff', 'woff2'] }
    ],
    properties: ['openFile']
  });

  if (result.canceled || result.filePaths.length === 0) {
    return null;
  }

  const filePath = result.filePaths[0];
  const fileName = path.basename(filePath);
  const ext = path.extname(filePath);
  const fontName = path.basename(filePath, ext);

  // Đọc file thành Data URL để WebView nạp qua FontFace ngay lập tức
  let dataUrl = '';
  try {
    const fontBuf = fs.readFileSync(filePath);
    const mimeMap = {
      '.ttf': 'font/ttf',
      '.otf': 'font/otf',
      '.woff': 'font/woff',
      '.woff2': 'font/woff2'
    };
    const mime = mimeMap[ext.toLowerCase()] || 'application/octet-stream';
    dataUrl = `data:${mime};base64,${fontBuf.toString('base64')}`;
  } catch (err) {
    logMsg('Error reading font file: ' + err);
  }

  return {
    filePath,
    fontName,
    fileName,
    dataUrl
  };
});

// 3. Gọi python backend phát hiện GPU
ipcMain.handle('detect-gpu', async () => {
  return new Promise((resolve) => {
    const { pythonExe, scriptPath, env } = getBackendConfig();
    const child = spawn(pythonExe, [scriptPath, '--action', 'detect_gpu'], { env });

    let stdoutData = '';

    child.stdout.on('data', (data) => {
      stdoutData += data.toString();
    });

    child.on('close', (code) => {
      if (code === 0) {
        try {
          const lines = stdoutData.trim().split('\n');
          for (const line of lines) {
            if (line.trim().startsWith('{')) {
              const res = JSON.parse(line);
              if (res.type === 'result') {
                resolve(res.gpus || []);
                return;
              }
            }
          }
        } catch (e) {
          console.error("Parse detect_gpu output failed:", e);
        }
      }
      resolve([]);
    });

    child.on('error', (err) => {
      console.error("Failed to start detect_gpu process:", err);
      resolve([]);
    });
  });
});

// 4. Hủy tiến trình Python đang chạy
ipcMain.handle('cancel-task', async () => {
  killActivePythonProcess();
  return true;
});

// 5. Chạy phân tích video bằng Whisper & NLP
ipcMain.handle('start-analysis', async (event, { videoPath, settings }) => {
  killActivePythonProcess();

  return new Promise((resolve, reject) => {
    const { pythonExe, scriptPath, cacheDir, env } = getBackendConfig();
    const uid = `${Date.now()}_${Math.random().toString(36).substring(2, 8)}`;
    const settingsPath = path.join(cacheDir, 'temp', `autocut_settings_${uid}.json`);

    // Ghi settings ra file tạm
    fs.writeFileSync(settingsPath, JSON.stringify(settings, null, 2), 'utf-8');

    // Chạy CLI Python
    const child = spawn(pythonExe, [
      scriptPath,
      '--action', 'analyze',
      '--input', videoPath,
      '--settings', settingsPath
    ], { env });

    activePythonProcess = child;

    let buffer = '';

    child.stdout.on('data', (data) => {
      buffer += data.toString();
      const lines = buffer.split('\n');
      buffer = lines.pop(); // Giữ lại dòng chưa hoàn chỉnh cuối cùng

      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const payload = JSON.parse(line);
          if (payload.type === 'progress') {
            safeSend('analysis-progress', {
              percent: payload.percent,
              message: payload.message
            });
          } else if (payload.type === 'result') {
            // Xóa file settings tạm
            try { fs.unlinkSync(settingsPath); } catch(e){}
            activePythonProcess = null;
            resolve(payload);
          } else if (payload.type === 'error') {
            try { fs.unlinkSync(settingsPath); } catch(e){}
            activePythonProcess = null;
            reject(new Error(payload.message));
          }
        } catch (e) {
          // Ghi log raw từ python nếu không parse được JSON
          safeSend('analysis-raw-log', line);
        }
      }
    });

    child.stderr.on('data', (data) => {
      safeSend('analysis-raw-log', data.toString());
    });

    child.on('close', (code) => {
      activePythonProcess = null;
      try { fs.unlinkSync(settingsPath); } catch(e){}
      if (code !== null && code !== 0) {
        reject(new Error(`Tiến trình Python thoát với mã lỗi: ${code}`));
      }
    });

    child.on('error', (err) => {
      activePythonProcess = null;
      try { fs.unlinkSync(settingsPath); } catch(e){}
      reject(err);
    });
  });
});

// 6. Chạy xuất video bằng FFmpeg
ipcMain.handle('start-processing', async (event, { videoPath, keepSegments, outputPath, settings }) => {
  killActivePythonProcess();

  return new Promise((resolve, reject) => {
    const { pythonExe, scriptPath, cacheDir, env } = getBackendConfig();
    const uid = `${Date.now()}_${Math.random().toString(36).substring(2, 8)}`;
    const settingsPath = path.join(cacheDir, 'temp', `autocut_settings_${uid}.json`);
    const cutsPath = path.join(cacheDir, 'temp', `autocut_cuts_${uid}.json`);

    let tempThumbPath = null;
    const procSettings = { ...settings };
    if (procSettings.thumbnail_data_url) {
      try {
        tempThumbPath = path.join(cacheDir, 'temp', `autocut_thumb_${uid}.png`);
        const base64Data = procSettings.thumbnail_data_url.replace(/^data:image\/\w+;base64,/, '');
        fs.writeFileSync(tempThumbPath, Buffer.from(base64Data, 'base64'));
        procSettings.thumbnail_path = tempThumbPath;
        delete procSettings.thumbnail_data_url;
      } catch (err) {
        logMsg('[Warning] Failed to write temp thumbnail: ' + err.message);
      }
    }

    const cleanup = () => {
      try { fs.unlinkSync(settingsPath); } catch(e){}
      try { fs.unlinkSync(cutsPath); } catch(e){}
      if (tempThumbPath) {
        try { fs.unlinkSync(tempThumbPath); } catch(e){}
      }
    };

    // Ghi các file JSON tạm
    fs.writeFileSync(settingsPath, JSON.stringify(procSettings, null, 2), 'utf-8');
    fs.writeFileSync(cutsPath, JSON.stringify(keepSegments, null, 2), 'utf-8');

    const child = spawn(pythonExe, [
      scriptPath,
      '--action', 'process',
      '--input', videoPath,
      '--output', outputPath,
      '--cuts', cutsPath,
      '--settings', settingsPath
    ], { env });

    activePythonProcess = child;
    let buffer = '';

    child.stdout.on('data', (data) => {
      buffer += data.toString();
      const lines = buffer.split('\n');
      buffer = lines.pop();

      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const payload = JSON.parse(line);
          if (payload.type === 'progress') {
            safeSend('processing-progress', {
              percent: payload.percent,
              message: payload.message
            });
          } else if (payload.type === 'error') {
            cleanup();
            activePythonProcess = null;
            reject(new Error(payload.message));
          }
        } catch (e) {
          safeSend('processing-raw-log', line);
        }
      }
    });

    child.stderr.on('data', (data) => {
      safeSend('processing-raw-log', data.toString());
    });

    child.on('close', (code) => {
      activePythonProcess = null;
      cleanup();
      if (code === 0) {
        resolve(true);
      } else {
        reject(new Error(`Tiến trình xuất video thoát với mã lỗi: ${code}`));
      }
    });

    child.on('error', (err) => {
      activePythonProcess = null;
      cleanup();
      reject(err);
    });
  });
});

// 7. Mở file trong explorer
ipcMain.handle('show-item-in-folder', async (event, filePath) => {
  if (fs.existsSync(filePath)) {
    shell.showItemInFolder(filePath);
    return true;
  }
  return false;
});

// 8. Phân tích nhanh thông tin video (probe)
ipcMain.handle('probe-video', async (event, videoPath) => {
  return new Promise((resolve, reject) => {
    const { pythonExe, scriptPath, env } = getBackendConfig();
    const child = spawn(pythonExe, [scriptPath, '--action', 'probe', '--input', videoPath], { env });

    let stdoutData = '';
    let stderrData = '';

    child.stdout.on('data', (data) => {
      stdoutData += data.toString();
    });

    child.stderr.on('data', (data) => {
      stderrData += data.toString();
    });

    child.on('close', (code) => {
      if (code === 0) {
        try {
          const lines = stdoutData.trim().split('\n');
          for (const line of lines) {
            if (line.trim().startsWith('{')) {
              const res = JSON.parse(line);
              if (res.type === 'result') {
                resolve(res.metadata);
                return;
              }
            }
          }
        } catch (e) {
          reject(new Error("Parse probe output failed: " + e.message));
          return;
        }
      }
      reject(new Error(stderrData || `Probe process exited with code ${code}`));
    });

    child.on('error', (err) => {
      reject(err);
    });
  });
});

// 9. B-Roll IPC Handlers
ipcMain.handle('select-broll-videos', async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    title: "Chọn danh sách các video B-Roll (góc quay minh họa)",
    filters: [
      { name: "File Video", extensions: ["mp4", "mov", "mkv", "avi", "webm", "m4v"] }
    ],
    properties: ['openFile', 'multiSelections']
  });

  if (result.canceled || result.filePaths.length === 0) {
    return [];
  }

  const brolls = [];
  for (const fpath of result.filePaths) {
    const stats = fs.statSync(fpath);
    brolls.push({
      path: fpath,
      name: path.basename(fpath),
      size: stats.size
    });
  }
  return brolls;
});

ipcMain.handle('select-broll-folder', async (event, passedFolderPath) => {
  let folderPath = typeof passedFolderPath === 'string' && passedFolderPath.trim() ? passedFolderPath.trim() : null;
  if (!folderPath) {
    const result = await dialog.showOpenDialog(mainWindow, {
      title: "Chọn thư mục chứa các video B-Roll",
      properties: ['openDirectory']
    });

    if (result.canceled || result.filePaths.length === 0) {
      return [];
    }

    folderPath = result.filePaths[0];
  }

  if (!fs.existsSync(folderPath)) {
    return [];
  }
  const entries = fs.readdirSync(folderPath);
  const videoExts = ['.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v'];
  const brolls = [];

  for (const entry of entries) {
    const ext = path.extname(entry).toLowerCase();
    if (videoExts.includes(ext)) {
      const fullPath = path.join(folderPath, entry);
      const stats = fs.statSync(fullPath);
      brolls.push({
        path: fullPath,
        name: entry,
        size: stats.size
      });
    }
  }
  return brolls;
});

let activeThumbWorkers = 0;
const thumbQueue = [];
function enqueueThumbTask(fn) {
  return new Promise((resolve) => {
    const run = async () => {
      activeThumbWorkers++;
      try {
        resolve(await fn());
      } catch (e) {
        resolve(null);
      } finally {
        activeThumbWorkers--;
        if (thumbQueue.length > 0) {
          const next = thumbQueue.shift();
          next();
        }
      }
    };
    if (activeThumbWorkers < 3) {
      run();
    } else {
      thumbQueue.push(run);
    }
  });
}

ipcMain.handle('generate-broll-thumbnail', async (event, videoPath) => {
  return enqueueThumbTask(async () => {
    try {
      const { ffmpegDir, cacheDir } = getBackendConfig();
      const ffmpegPath = ffmpegDir ? path.join(ffmpegDir, 'ffmpeg.exe') : 'ffmpeg';
      const thumbsDir = path.join(cacheDir, 'broll_thumbs');
      fs.mkdirSync(thumbsDir, { recursive: true });
      const st = fs.statSync(videoPath);
      const hash = crypto.createHash('sha256').update(`${path.resolve(videoPath)}|${st.size}|${st.mtimeMs}`).digest('hex').slice(0, 16);
      const cachedThumb = path.join(thumbsDir, `${hash}.jpg`);

      if (fs.existsSync(cachedThumb) && fs.statSync(cachedThumb).size > 512) {
        const b64Cached = fs.readFileSync(cachedThumb, 'base64');
        return `data:image/jpeg;base64,${b64Cached}`;
      }

      const runThumbFfmpeg = (useHwaccel) => new Promise((resolve) => {
        const args = ['-y'];
        if (useHwaccel) args.push('-hwaccel', 'auto');
        args.push('-ss', '0.8', '-i', videoPath, '-frames:v', '1', '-vf', 'scale=280:-2', '-q:v', '5', cachedThumb);
        execFile(ffmpegPath, args, { windowsHide: true }, (err) => {
          resolve(!err && fs.existsSync(cachedThumb) && fs.statSync(cachedThumb).size > 256);
        });
      });

      let ok = await runThumbFfmpeg(true);
      if (!ok) {
        ok = await runThumbFfmpeg(false);
      }
      if (ok) {
        const b64 = fs.readFileSync(cachedThumb, 'base64');
        return `data:image/jpeg;base64,${b64}`;
      }
    } catch (e) {
      logMsg('[Warning] Failed to generate broll thumbnail: ' + e);
    }
    return null;
  });
});

ipcMain.handle('analyze-broll', async (event, { words, brolls, brollSettings, llmApiKey, nlpEngine, llmModel }) => {
  killActivePythonProcess();

  return new Promise((resolve) => {
    const { pythonExe, scriptPath, cacheDir, env } = getBackendConfig();
    const settingsPath = path.join(cacheDir, 'temp', `broll_analyze_${Date.now()}_${Math.random().toString(36).substring(2, 7)}.json`);

    const payload = {
      words: words || [],
      brolls: brolls || [],
      broll_settings: brollSettings || {},
      llm_api_key: llmApiKey || '',
      nlp_engine: nlpEngine || 'local',
      llm_model: llmModel || 'gemini-2.5-flash'
    };

    fs.writeFileSync(settingsPath, JSON.stringify(payload, null, 2), 'utf-8');

    const child = spawn(pythonExe, [
      scriptPath,
      '--action', 'analyze_broll',
      '--settings', settingsPath
    ], { env });

    activePythonProcess = child;
    let stdoutData = '';
    let stderrData = '';

    child.stdout.on('data', (data) => {
      const str = data.toString();
      stdoutData += str;
      const lines = str.split('\n');
      for (const line of lines) {
        const trimmed = line.trim();
        if (trimmed.startsWith('{')) {
          try {
            const p = JSON.parse(trimmed);
            if (p.type === 'progress') {
              const msg = p.message || '';
              const pct = p.percent !== undefined ? p.percent : (p.progress || 0);
              safeSend('analysis-progress', { percent: pct, progress: pct, message: msg });
              if (msg) {
                safeSend('analysis-raw-log', msg);
              }
            }
          } catch (_) {}
        }
      }
    });
    child.stderr.on('data', (data) => {
      stderrData += data.toString();
    });

    child.on('close', (code) => {
      if (activePythonProcess === child) activePythonProcess = null;
      try { fs.unlinkSync(settingsPath); } catch (_) {}
      if (code === 0) {
        try {
          const lines = stdoutData.trim().split('\n');
          for (const line of lines) {
            if (line.trim().startsWith('{')) {
              const res = JSON.parse(line.trim());
              if (res.type === 'result') {
                resolve({
                  placements: res.broll_placements || [],
                  updatedBrolls: res.updated_brolls || [],
                  apiError: res.api_error || false,
                  projectCanvas: res.project_canvas || null,
                  productContext: res.product_context || null
                });
                return;
              }
            }
          }
        } catch (e) {
          console.error("Parse analyze_broll output failed:", e);
        }
      }
      logMsg('[analyze-broll] Python process exited with code ' + code + ': ' + stderrData);
      resolve({ placements: [], updatedBrolls: [] });
    });

    child.on('error', (err) => {
      if (activePythonProcess === child) activePythonProcess = null;
      try { fs.unlinkSync(settingsPath); } catch (_) {}
      console.error("Failed to start analyze_broll process:", err);
      resolve({ placements: [], updatedBrolls: [], apiError: true });
    });
  });
});


