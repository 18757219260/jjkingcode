// An atomic lease also covers a pending browser permission prompt.
let owner: symbol | null = null;

export function claimMicrophone(): () => void {
  if (owner !== null) throw new Error('麦克风正在使用中，请先停止当前录音。');
  const token = Symbol('microphone');
  owner = token;
  return () => { if (owner === token) owner = null; };
}
