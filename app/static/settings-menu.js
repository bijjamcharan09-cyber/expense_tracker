/* Settings & Account Header Menu */
(() => {
  function syncActiveLinks(panel) {
    if (!panel) return;
    const path = window.location.pathname;
    const hash = window.location.hash;
    const items = panel.querySelectorAll('[data-settings-item]');

    if (path === '/' || path === '/api/index' || path === '/api/index.py') {
      const dashItem = panel.querySelector('[data-settings-item="dashboard"]');
      const txItem = panel.querySelector('[data-settings-item="transactions"]');
      const txActive = hash === '#list-h';
      if (dashItem) {
        dashItem.classList.toggle('active', !txActive);
        if (!txActive) dashItem.setAttribute('aria-current', 'page');
        else dashItem.removeAttribute('aria-current');
      }
      if (txItem) {
        txItem.classList.toggle('active', txActive);
        if (txActive) txItem.setAttribute('aria-current', 'page');
        else txItem.removeAttribute('aria-current');
      }
    }

    if (path === '/profile') {
      const avatarItem = panel.querySelector('[data-settings-item="avatar"]');
      const profileItem = panel.querySelector('[data-settings-item="profile"]');
      const avatarActive = hash === '#profile-picture-section';
      if (avatarItem) {
        avatarItem.classList.toggle('active', avatarActive);
        if (avatarActive) avatarItem.setAttribute('aria-current', 'page');
        else avatarItem.removeAttribute('aria-current');
      }
      if (profileItem) {
        profileItem.classList.toggle('active', !avatarActive);
        if (!avatarActive) profileItem.setAttribute('aria-current', 'page');
        else profileItem.removeAttribute('aria-current');
      }
    }

    items.forEach(item => {
      item.addEventListener('click', () => {
        // Close menu cleanly when navigating to an in-page hash anchor
        const href = item.getAttribute('href') || '';
        if (href.includes('#')) {
          const [targetPath] = href.split('#');
          if (!targetPath || targetPath === window.location.pathname) {
            setTimeout(() => syncActiveLinks(panel), 0);
            closeMenu();
          }
        }
      });
    });
  }

  let menuWrap = null;
  let triggerBtn = null;
  let menuPanel = null;

  function fitMenuToViewport() {
    if (!menuPanel || menuPanel.hidden) return;
    menuPanel.style.maxHeight = '';
    const rect = menuPanel.getBoundingClientRect();
    const available = Math.max(220, Math.floor(window.innerHeight - rect.top - 12));
    menuPanel.style.maxHeight = `${available}px`;
  }

  function openMenu() {
    if (!triggerBtn || !menuPanel) return;
    menuPanel.hidden = false;
    triggerBtn.setAttribute('aria-expanded', 'true');
    fitMenuToViewport();
  }

  function closeMenu() {
    if (!triggerBtn || !menuPanel) return;
    menuPanel.hidden = true;
    menuPanel.style.maxHeight = '';
    triggerBtn.setAttribute('aria-expanded', 'false');
  }

  document.addEventListener('DOMContentLoaded', () => {
    menuWrap = document.getElementById('settings-menu-wrap');
    triggerBtn = document.getElementById('settings-menu-btn');
    menuPanel = document.getElementById('settings-menu-panel');
    if (!menuWrap || !triggerBtn || !menuPanel) return;

    syncActiveLinks(menuPanel);

    triggerBtn.addEventListener('click', event => {
      event.stopPropagation();
      const isOpen = !menuPanel.hidden;
      if (isOpen) {
        closeMenu();
      } else {
        openMenu();
      }
    });

    document.addEventListener('click', event => {
      if (!menuPanel.hidden && !menuWrap.contains(event.target)) {
        closeMenu();
      }
    });

    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !menuPanel.hidden) {
        closeMenu();
        triggerBtn.focus();
      }
    });

    window.addEventListener('hashchange', () => syncActiveLinks(menuPanel));
    window.addEventListener('resize', fitMenuToViewport);
  });
})();
