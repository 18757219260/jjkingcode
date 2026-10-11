/* Bootstrap: instantiate ChatApp once all mixin modules have loaded,
 * then wire keyboard + sidebar click-outside handlers. */

const app = new ChatApp();
window.app = app;
app.initTheme();
app.bootstrap();
app._showWelcome();

const promptInput = document.getElementById('prompt-input');
promptInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    if (!app._isBusy) app.send();
  }
});
promptInput.addEventListener('input', () => {
  promptInput.style.height = 'auto';
  promptInput.style.height = Math.min(promptInput.scrollHeight, 200) + 'px';
});

document.getElementById('main').addEventListener('click', (e) => {
  if (e.target.closest('.menu-btn')) return;
  document.getElementById('sidebar').classList.remove('open');
});

