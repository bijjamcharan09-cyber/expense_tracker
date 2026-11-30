/* Progressive Web App (PWA) Registration, Install Prompt, and Network State */
(() => {
  let deferredInstallPrompt = null;

  function isStandaloneMode() {
    return (
      window.matchMedia('(display-mode: standalone)').matches ||
      window.navigator.standalone === true
    );
  }

  function updateInstallButtons(visible) {
    document.querySelectorAll('[data-pwa-install]').forEach(btn => {
      btn.hidden = !visible || isStandaloneMode();
    });
  }

  function updateOfflineBanner() {
    const banner = document.getElementById('pwa-offline-banner');
    if (banner) {
      banner.hidden = navigator.onLine;
    }
  }

  function registerServiceWorker() {
    if (!('serviceWorker' in navigator)) return;
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(err => {
      console.warn('Service worker registration failed:', err);
    });
  }

  if ('serviceWorker' in navigator) {
    if (document.readyState === 'complete') {
      registerServiceWorker();
    } else {
      window.addEventListener('load', registerServiceWorker);
    }
  }

  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault();
    deferredInstallPrompt = event;
    updateInstallButtons(true);
  });

  window.addEventListener('appinstalled', () => {
    deferredInstallPrompt = null;
    updateInstallButtons(false);
  });

  document.addEventListener('DOMContentLoaded', () => {
    if (isStandaloneMode()) {
      document.body.classList.add('pwa-standalone');
      updateInstallButtons(false);
    } else if (deferredInstallPrompt) {
      updateInstallButtons(true);
    }

    document.querySelectorAll('[data-pwa-install]').forEach(btn => {
      btn.addEventListener('click', async () => {
        if (!deferredInstallPrompt) return;
        btn.disabled = true;
        try {
          deferredInstallPrompt.prompt();
          const choice = await deferredInstallPrompt.userChoice;
          if (choice && choice.outcome === 'accepted') {
            deferredInstallPrompt = null;
            updateInstallButtons(false);
          }
        } finally {
          btn.disabled = false;
        }
      });
    });

    updateOfflineBanner();
  });

  window.addEventListener('online', updateOfflineBanner);
  window.addEventListener('offline', updateOfflineBanner);
})();
