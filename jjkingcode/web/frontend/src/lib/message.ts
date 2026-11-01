export function displayUserPrompt(prompt: string, filenames: string[] = [], skill: string | null = null, fileNames: string[] = [], mapSummary?: string): string {
  let text = prompt.trim() || (fileNames.length ? filenames.length ? '请处理所选附件和资料文件。' : '请处理所选资料文件。'
    : filenames.length ? '请整理所选附件内容。' : skill ? `请使用 ${skill}。` : '');
  if (mapSummary && !prompt.trim()) text = fileNames.length || filenames.length ? '请处理所选输入。' : skill ? `请使用 ${skill}。` : '请处理所选地图范围。';
  return text + (filenames.length ? `\n\n附件：${filenames.join('、')}` : '') + (fileNames.length ? `\n\n资料：${fileNames.join('、')}` : '') + (mapSummary ? `\n\n地图：${mapSummary}` : '');
}
