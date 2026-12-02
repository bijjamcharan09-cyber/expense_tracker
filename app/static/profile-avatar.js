/* Profile Picture Upload, Preview, Validation, and Removal */
(() => {
  const MAX_BYTES = 2 * 1024 * 1024;
  const ALLOWED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);

  function showFeedback(el, message, isError) {
    if (!el) return;
    el.textContent = message;
    el.hidden = !message;
    el.className = isError ? 'alert alert-error' : 'alert alert-success';
  }

  function syncAvatarImages(avatarUrl) {
    document.querySelectorAll('[data-user-avatar-img]').forEach(img => {
      if (avatarUrl) {
        img.src = avatarUrl;
        img.hidden = false;
      } else {
        img.removeAttribute('src');
        img.hidden = true;
      }
    });
    document.querySelectorAll('[data-user-avatar-fallback]').forEach(fallback => {
      fallback.hidden = Boolean(avatarUrl);
    });
  }

  function validateAvatarFile(file) {
    if (!file) {
      return 'Please choose an image file to upload.';
    }
    if (!ALLOWED_TYPES.has(file.type)) {
      return 'Unsupported file type. Please choose a PNG, JPG, or WEBP image.';
    }
    if (file.size <= 0) {
      return 'Selected image file is empty.';
    }
    if (file.size > MAX_BYTES) {
      return 'Profile picture must be 2 MB or smaller.';
    }
    return null;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const fileInput = document.getElementById('avatar-file-input');
    const uploadForm = document.getElementById('avatar-upload-form');
    const deleteForm = document.getElementById('avatar-delete-form');
    const uploadBtn = document.getElementById('btn-upload-avatar');
    const deleteBtn = document.getElementById('btn-delete-avatar');
    const feedbackEl = document.getElementById('avatar-upload-feedback');
    const previewImg = document.getElementById('avatar-preview-img');
    const previewFallback = document.getElementById('avatar-preview-fallback');
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');

    if (!fileInput || !uploadForm) return;

    if (window.location.hash === '#profile-picture-section') {
      const section = document.getElementById('profile-picture-section');
      if (section) {
        section.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }

    function setLocalPreview(dataUrl) {
      if (previewImg) {
        if (dataUrl) {
          previewImg.src = dataUrl;
          previewImg.hidden = false;
        } else {
          previewImg.removeAttribute('src');
          previewImg.hidden = true;
        }
      }
      if (previewFallback) {
        previewFallback.hidden = Boolean(dataUrl);
      }
    }

    fileInput.addEventListener('change', () => {
      showFeedback(feedbackEl, '', false);
      const file = fileInput.files && fileInput.files[0];
      if (!file) {
        return;
      }

      const validationError = validateAvatarFile(file);
      if (validationError) {
        showFeedback(feedbackEl, validationError, true);
        fileInput.value = '';
        if (uploadBtn) uploadBtn.disabled = true;
        return;
      }

      const reader = new FileReader();
      reader.onload = e => {
        const result = e.target && e.target.result;
        if (typeof result === 'string') {
          setLocalPreview(result);
        }
      };
      reader.readAsDataURL(file);
      if (uploadBtn) uploadBtn.disabled = false;
    });

    uploadForm.addEventListener('submit', async event => {
      const file = fileInput.files && fileInput.files[0];
      const validationError = validateAvatarFile(file);
      if (validationError) {
        event.preventDefault();
        showFeedback(feedbackEl, validationError, true);
        return;
      }

      if (!window.fetch) return;
      event.preventDefault();
      if (uploadBtn) {
        uploadBtn.disabled = true;
        uploadBtn.textContent = 'Uploading...';
      }

      try {
        const formData = new FormData();
        formData.append('avatar', file);
        const csrfToken = csrfMeta ? csrfMeta.getAttribute('content') : '';
        const res = await fetch('/api/profile/avatar', {
          method: 'POST',
          credentials: 'same-origin',
          headers: csrfToken ? { 'X-CSRF-Token': csrfToken } : {},
          body: formData,
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.error || 'Failed to upload profile picture.');
        }

        syncAvatarImages(data.avatar_url);
        setLocalPreview(data.avatar_url);
        if (deleteForm) deleteForm.hidden = false;
        fileInput.value = '';
        showFeedback(feedbackEl, data.message || 'Profile picture updated successfully.', false);
      } catch (err) {
        showFeedback(feedbackEl, err.message || 'Upload failed.', true);
      } finally {
        if (uploadBtn) {
          uploadBtn.disabled = false;
          uploadBtn.textContent = 'Save Profile Picture';
        }
      }
    });

    if (deleteForm && deleteBtn) {
      deleteForm.addEventListener('submit', async event => {
        if (!window.fetch) return;
        event.preventDefault();
        deleteBtn.disabled = true;
        try {
          const csrfToken = csrfMeta ? csrfMeta.getAttribute('content') : '';
          const res = await fetch('/api/profile/avatar', {
            method: 'DELETE',
            credentials: 'same-origin',
            headers: csrfToken ? { 'X-CSRF-Token': csrfToken } : {},
          });
          const data = await res.json();
          if (!res.ok) {
            throw new Error(data.error || 'Failed to remove profile picture.');
          }
          syncAvatarImages(null);
          setLocalPreview(null);
          deleteForm.hidden = true;
          fileInput.value = '';
          showFeedback(feedbackEl, data.message || 'Profile picture removed.', false);
        } catch (err) {
          showFeedback(feedbackEl, err.message || 'Could not remove profile picture.', true);
        } finally {
          deleteBtn.disabled = false;
        }
      });
    }
  });
})();
