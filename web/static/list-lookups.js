document.addEventListener('DOMContentLoaded', () => {
  const rows = [...document.querySelectorAll('[data-auto-lookup][data-needed="true"]')];
  if (!rows.length) return;

  const pending = [];
  let active = 0;
  const concurrency = 2;

  function render(row, payload) {
    const panel = row.querySelector('[data-lookup-results]');
    panel.replaceChildren();
    for (const candidate of payload.candidates || []) {
      const link = document.createElement('a');
      link.href = candidate.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.className = `lookup-candidate lookup-${candidate.kind}`;
      link.textContent = candidate.title;
      link.title = candidate.source;
      panel.append(link);
    }
    if (!panel.children.length) panel.textContent = 'No online matches found.';
    panel.dataset.state = payload.error ? 'partial' : 'ready';
  }

  async function run(row) {
    const panel = row.querySelector('[data-lookup-results]');
    panel.dataset.state = 'loading';
    panel.textContent = 'Looking online…';
    const params = new URLSearchParams({ q: row.dataset.lookupQuery });
    try {
      const response = await fetch(`/api/list-lookup/${encodeURIComponent(row.dataset.lookupKind)}?${params}`);
      const payload = await response.json();
      if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      render(row, payload);
    } catch (_) {
      panel.dataset.state = 'error';
      panel.textContent = 'Online lookup unavailable.';
    }
  }

  function drain() {
    while (active < concurrency && pending.length) {
      const row = pending.shift();
      active += 1;
      run(row).finally(() => { active -= 1; drain(); });
    }
  }

  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting || entry.target.dataset.lookupQueued) continue;
      entry.target.dataset.lookupQueued = 'true';
      observer.unobserve(entry.target);
      pending.push(entry.target);
    }
    drain();
  }, { rootMargin: '300px 0px' });
  rows.forEach(row => observer.observe(row));
});
