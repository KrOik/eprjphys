  const AboutModal = (() => {
    function enableMaximize(dialog) {
      const surface = dialog.querySelector('.jlc-rules-dialog');
      const header = surface.querySelector('.jlc-rules-head');
      const actions = header.querySelector('.jlc-rules-head-actions');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn btn-xs btn-ghost about-maximize';
      actions.insertBefore(button, actions.lastElementChild);
      function sync() {
        const expanded = surface.classList.contains('maximized');
        button.title = expanded ? '还原窗口' : '最大化窗口';
        button.setAttribute('aria-label', button.title);
        const path = expanded ? 'M5 4V2H14V11H12 M2 5H11V14H2Z' : 'M2 2H14V14H2Z';
        button.innerHTML = `<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="${path}" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>`;
      }
      function toggle() {
        surface.classList.toggle('maximized');
        sync();
      }
      sync();
      button.addEventListener('click', toggle);
      header.addEventListener('dblclick', (ev) => {
        if (!ev.target.closest('.jlc-rules-head-actions')) toggle();
      });
    }

    function configure(dialog, initialId, triggerId, close, { maximizable = false } = {}) {
      if (maximizable) enableMaximize(dialog);
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.configure(dialog, initialId, triggerId, close, { visibility: 'class' });
      }
    }

    function open(dialog, opener) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.open(dialog, opener);
      } else if (dialog) {
        dialog.classList.add('open');
        dialog.showModal?.();
      }
    }

    function close(dialog) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.close(dialog);
      } else if (dialog) {
        dialog.close?.();
        dialog.classList.remove('open');
      }
    }

    return { configure, open, close };
  })();
