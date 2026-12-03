const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  getPathForFile: (file) => {
    try {
      if (webUtils && typeof webUtils.getPathForFile === 'function') {
        const p = webUtils.getPathForFile(file);
        if (p) return p;
      }
    } catch (_) {}
    return (file && file.path) ? file.path : '';
  },
  resolveDroppedPaths: (paths, mode) => ipcRenderer.invoke('resolve-dropped-paths', { paths, mode }),
  selectVideo: () => ipcRenderer.invoke('select-video'),
  selectOutput: (defaultName) => ipcRenderer.invoke('select-output', defaultName),
  exportSrt: (payload) => ipcRenderer.invoke('export-srt', payload),
  exportThumbnailImage: (payload) => ipcRenderer.invoke('export-thumbnail-image', payload),
  detectGpu: () => ipcRenderer.invoke('detect-gpu'),
  cancelTask: () => ipcRenderer.invoke('cancel-task'),
  getSystemFonts: () => ipcRenderer.invoke('get-system-fonts'),
  selectFontFile: () => ipcRenderer.invoke('select-font-file'),
  
  startAnalysis: (payload) => ipcRenderer.invoke('start-analysis', payload),
  onAnalysisProgress: (callback) => {
    const listener = (event, data) => callback(data);
    ipcRenderer.on('analysis-progress', listener);
    return () => ipcRenderer.removeListener('analysis-progress', listener);
  },
  onAnalysisRawLog: (callback) => {
    const listener = (event, data) => callback(data);
    ipcRenderer.on('analysis-raw-log', listener);
    return () => ipcRenderer.removeListener('analysis-raw-log', listener);
  },

  startProcessing: (payload) => ipcRenderer.invoke('start-processing', payload),
  onProcessingProgress: (callback) => {
    const listener = (event, data) => callback(data);
    ipcRenderer.on('processing-progress', listener);
    return () => ipcRenderer.removeListener('processing-progress', listener);
  },
  onProcessingRawLog: (callback) => {
    const listener = (event, data) => callback(data);
    ipcRenderer.on('processing-raw-log', listener);
    return () => ipcRenderer.removeListener('processing-raw-log', listener);
  },

  showItemInFolder: (filePath) => ipcRenderer.invoke('show-item-in-folder', filePath),
  probeVideo: (videoPath) => ipcRenderer.invoke('probe-video', videoPath),
  exportPremiereXml: (payload) => ipcRenderer.invoke('export-premiere-xml', payload),
  exportCapcutDraft: (payload) => ipcRenderer.invoke('export-capcut-draft', payload),
  exportFilmoraProject: (payload) => ipcRenderer.invoke('export-filmora-project', payload),
  exportEdl: (payload) => ipcRenderer.invoke('export-edl', payload),
  selectBrollVideos: () => ipcRenderer.invoke('select-broll-videos'),
  selectBrollFolder: (folderPath) => ipcRenderer.invoke('select-broll-folder', folderPath),
  scanBrollFolder: (folderPath) => ipcRenderer.invoke('select-broll-folder', folderPath),
  showSaveDialog: (options) => ipcRenderer.invoke('show-save-dialog', options),
  exportVideoWithBroll: (payload) => ipcRenderer.invoke('export-video-with-broll', payload),
  analyzeBroll: (payload) => ipcRenderer.invoke('analyze-broll', payload),
  generateBrollThumbnail: (payload) => ipcRenderer.invoke('generate-broll-thumbnail', payload),
  generateProxy: (videoPath) => ipcRenderer.invoke('generate-proxy', videoPath),
  generateFilmstrip: (videoPath) => ipcRenderer.invoke('generate-filmstrip', videoPath),
  detectAiHardware: () => ipcRenderer.invoke('detect-ai-hardware')
});
