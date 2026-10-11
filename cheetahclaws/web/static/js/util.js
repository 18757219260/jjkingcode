/* Small helpers shared across ChatApp modules. */

Object.assign(ChatApp.prototype, {
  _escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({
      '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
    }[c]));
  },

  _esc(s) {
    const d = document.createElement('div');
    d.textContent = s || '';
    return d.innerHTML;
  },

  _fmtRelTime(epochSec) {
    if (!epochSec) return '';
    const diff = Date.now() / 1000 - epochSec;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return `${Math.floor(diff/60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff/3600)} 小时前`;
    if (diff < 86400 * 7) return `${Math.floor(diff/86400)} 天前`;
    return new Date(epochSec * 1000).toLocaleDateString();
  },

  _scrollBottom() {
    const el = document.getElementById('messages');
    requestAnimationFrame(() => { el.scrollTop = el.scrollHeight; });
  },

  _renderMd(text) {
    try {
      // Escape raw HTML before markdown parsing; generated tags are then
      // restricted to formatting elements and safe link destinations below.
      const clean = (text || '').replace(/<\/?[a-zA-Z][^>]*>/g, (tag) =>
        tag.replace(/</g, '&lt;').replace(/>/g, '&gt;')
      );
      const rendered = marked.parse(clean, {breaks: true});
      const template = document.createElement('template');
      template.innerHTML = rendered;
      const allowed = new Set([
        'a','abbr','b','blockquote','br','code','del','details','em','h1','h2',
        'h3','h4','h5','h6','hr','i','kbd','li','ol','p','pre','s','strong',
        'sub','summary','sup','table','tbody','td','th','thead','tr','ul',
      ]);
      const discard = new Set([
        'base','button','embed','form','iframe','input','link','math','meta',
        'object','option','script','select','source','style','svg','template',
        'textarea','video','audio',
      ]);
      const cleanTree = (parent) => {
        Array.from(parent.childNodes).forEach(node => {
          if (node.nodeType !== Node.ELEMENT_NODE) {
            if (node.nodeType !== Node.TEXT_NODE) node.remove();
            return;
          }
          const tag = node.localName.toLowerCase();
          if (discard.has(tag)) {
            node.remove();
            return;
          }
          cleanTree(node);
          if (!allowed.has(tag)) {
            while (node.firstChild) node.parentNode.insertBefore(node.firstChild, node);
            node.remove();
            return;
          }
          Array.from(node.attributes).forEach(attribute => {
            const name = attribute.name.toLowerCase();
            if (tag === 'a' && name === 'href') {
              const href = attribute.value.trim();
              const compact = href.replace(/[\u0000- \u007f]/g, '');
              const external = /^(https?:\/\/|mailto:)/i.test(compact);
              const relative = !/^[a-z][a-z0-9+.-]*:/i.test(compact)
                && !compact.startsWith('//') && !compact.startsWith('\\\\');
              let safe = external || relative;
              if (safe) {
                try {
                  const url = new URL(href, window.location.href);
                  safe = ['http:', 'https:', 'mailto:'].includes(url.protocol);
                } catch (_) { safe = false; }
              }
              if (!safe) node.removeAttribute(attribute.name);
            } else if (!(tag === 'a' && name === 'title')) {
              node.removeAttribute(attribute.name);
            }
          });
        });
      };
      cleanTree(template.content);
      return template.innerHTML;
    } catch(e) { return this._esc(text); }
  },
});
