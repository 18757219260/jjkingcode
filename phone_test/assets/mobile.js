(() => {
  const mq = window.matchMedia('(max-width: 1099px)');
  let baselineHeight = window.innerHeight;

  function isEditable(el) {
    if (!el || !(el instanceof HTMLElement)) return false;
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    if (tag === 'TEXTAREA') return !el.readOnly && !el.disabled;
    if (tag === 'INPUT') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      return !['checkbox', 'radio', 'button', 'submit', 'reset', 'file', 'hidden'].includes(type);
    }
    return false;
  }

  function clearKeyboardState() {
    document.body.classList.remove('phone-kb-open');
    document.documentElement.style.removeProperty('--phone-vh');
  }

  function updateViewport() {
    if (!mq.matches) {
      clearKeyboardState();
      return;
    }
    const vv = window.visualViewport;
    if (!vv) return;

    if (vv.height > baselineHeight) {
      baselineHeight = vv.height;
    }

    const kbOpen = baselineHeight - vv.height > 120 && isEditable(document.activeElement);
    if (kbOpen) {
      document.body.classList.add('phone-kb-open');
      document.documentElement.style.setProperty('--phone-vh', `${Math.round(vv.height)}px`);
    } else {
      clearKeyboardState();
      if (!isEditable(document.activeElement)) {
        baselineHeight = Math.max(baselineHeight, vv.height, window.innerHeight);
      }
    }
  }

  function handleOrientationChange() {
    setTimeout(() => {
      const vv = window.visualViewport;
      baselineHeight = vv ? vv.height : window.innerHeight;
      updateViewport();
    }, 150);
  }

  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', updateViewport);
    window.visualViewport.addEventListener('scroll', updateViewport);
  }
  window.addEventListener('orientationchange', handleOrientationChange);
  mq.addEventListener('change', updateViewport);

  document.addEventListener('focusin', (event) => {
    if (!mq.matches) return;
    const target = event.target;
    updateViewport();
    if (target instanceof HTMLElement && target.id === 'prompt-input') {
      requestAnimationFrame(() => {
        try {
          target.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        } catch {
          /* Ignore unsupported scroll options. */
        }
      });
    }
  });

  document.addEventListener('focusout', () => {
    if (!mq.matches) return;
    setTimeout(updateViewport, 60);
  });
})();