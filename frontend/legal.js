(() => {
  const apiBase = window.CRICKET_API_BASE || 'http://127.0.0.1:8000';

  fetch(`${apiBase}/legal/info`, { headers: { Accept: 'application/json' } })
    .then(response => {
      if (!response.ok) throw new Error(`Legal info request failed (${response.status})`);
      return response.json();
    })
    .then(response => {
      const details = response.data || response;
      document.querySelectorAll('[data-company-name]').forEach(element => {
        element.textContent = details.company_name || 'Business/legal name is not configured';
      });
      document.querySelectorAll('[data-support-email]').forEach(element => {
        if (details.support_email) {
          element.href = `mailto:${details.support_email}`;
          element.textContent = details.support_email;
        } else {
          element.removeAttribute('href');
          element.textContent = 'Support email is not configured';
        }
      });
    })
    .catch(error => console.error('Could not load legal contact details:', error));
})();
