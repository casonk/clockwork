document.addEventListener('DOMContentLoaded', () => {
  const REGION_KEY = 'clockwork-lookup-region';
  const REGION_NAMES = { us: 'United States', jp: 'Japan' };

  function storedRegion() {
    try {
      const value = localStorage.getItem(REGION_KEY);
      return Object.hasOwn(REGION_NAMES, value || '') ? value : '';
    } catch (_) {
      return '';
    }
  }

  const region = storedRegion();

  // A per-browser store region. "Default" follows the server's CLOCKWORK_LOOKUP_REGION.
  function addRegionPicker() {
    const main = document.querySelector('main');
    if (!main || !document.querySelector('[data-auto-lookup]')) return null;
    const label = document.createElement('label');
    label.style.cssText = 'display:flex;justify-content:flex-end;align-items:center;gap:6px;margin-bottom:8px;color:var(--muted);font-size:12px;';
    label.textContent = 'Lookup region';
    const select = document.createElement('select');
    select.style.cssText = 'background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:4px 6px;font:inherit;';
    for (const [value, name] of [['', 'Default'], ...Object.entries(REGION_NAMES)]) {
      select.add(new Option(name, value, false, value === region));
    }
    select.addEventListener('change', () => {
      try {
        if (select.value) localStorage.setItem(REGION_KEY, select.value);
        else localStorage.removeItem(REGION_KEY);
      } catch (_) {
        return;
      }
      window.location.reload();
    });
    label.append(select);
    main.prepend(label);
    return select;
  }

  const picker = addRegionPicker();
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
    if (region) params.set('region', region);
    try {
      const response = await fetch(`/api/list-lookup/${encodeURIComponent(row.dataset.lookupKind)}?${params}`);
      const payload = await response.json();
      if (!response.ok || !payload.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      const fallback = REGION_NAMES[payload.default_region];
      if (picker && fallback) picker.options[0].text = `Default (${fallback})`;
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
