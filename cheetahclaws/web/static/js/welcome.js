/* Simple agricultural welcome state with prompt-only suggestions. */

Object.assign(ChatApp.prototype, {
  _showWelcome() {
    const messages = document.getElementById('messages');
    messages.replaceChildren();

    const spacer = document.createElement('div');
    spacer.style.flex = '1';
    messages.appendChild(spacer);

    const welcome = document.createElement('section');
    welcome.style.cssText = 'width:100%;max-width:760px;margin:0 auto;padding:20px 0 36px';
    const title = document.createElement('h1');
    title.textContent = '今天地里有什么事？';
    title.style.cssText = 'margin:0 0 10px;font-size:28px;font-weight:650;line-height:1.35';
    welcome.appendChild(title);

    const examples = [
      '这两天有雨，水稻田间管理要注意什么？',
      '帮我梳理一下本周小麦田的巡查重点。',
    ];
    examples.forEach(example => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = example;
      button.style.cssText = 'display:block;width:100%;min-height:48px;margin:8px 0;padding:10px 12px;text-align:left;border:1px solid var(--border);border-radius:10px;background:var(--surface)';
      button.addEventListener('click', () => {
        const input = document.getElementById('prompt-input');
        input.value = example;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        input.focus();
      });
      welcome.appendChild(button);
    });

    messages.appendChild(welcome);
  },
});
