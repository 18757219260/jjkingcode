// An atomic lease also covers a pending browser permission prompt.
let owner: symbol | null = null;

export function claimMicrophone(): () => void {
  if (owner !== null) throw new Error('麦克风正在录音或实时识别，请先停止当前录入。');
  const token = Symbol('microphone');
  owner = token;
  return () => { if (owner === token) owner = null; };
}
