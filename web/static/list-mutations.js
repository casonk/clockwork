document.addEventListener('DOMContentLoaded', () => {
  const main = document.querySelector('main[data-list-api]');
  if (!main) return;

  const same = (left, right) => String(left || '').toLocaleLowerCase() === String(right || '').toLocaleLowerCase();
  const flash = (message, type = 'error') => {
    let list = document.querySelector('.flash-list, #flash-list');
    if (!list) {
      list = document.createElement('div');
      list.className = 'flash-list';
      main.before(list);
    }
    const item = document.createElement('div');
    item.className = `flash ${type}`;
    item.textContent = message;
    list.append(item);
    window.setTimeout(() => item.remove(), 6000);
  };

  const canonicalItem = (data, body) => {
    const category = (data.categories || []).find(cat => same(cat.name, body.category));
    if (!category) return null;
    return (category.items || []).find(item => {
      const value = item.name || item.title || item.ticker;
      return same(value, body.item) && (!body.repo || same(item.repo, body.repo));
    }) || null;
  };

  const updateSummary = data => {
    const items = (data.categories || []).flatMap(category => category.items || []);
    const total = items.length;
    const done = items.filter(item => Boolean(item[main.dataset.statusField])).length;
    const todo = total - done;
    main.dataset.total = String(total);
    const summary = document.querySelector('[data-list-summary]');
    if (summary) {
      if (!total) {
        summary.textContent = 'No items yet';
      } else if (main.dataset.listKind === 'groceries') {
        const favorites = items.filter(item => Boolean(item.favorite)).length;
        summary.textContent = `${done} / ${total} stocked${favorites ? ` · ${favorites} starred` : ''}`;
      } else if (main.dataset.listKind === 'shopping') {
        summary.textContent = `${done} / ${total} owned`;
      } else {
        summary.textContent = `${done} ${main.dataset.doneLabel} · ${todo} ${main.dataset.todoLabel}`;
      }
    }
    const progress = document.querySelector('[data-list-progress]');
    if (progress) progress.style.width = `${total ? Math.round(done / total * 100) : 0}%`;
    const needed = document.querySelector('[data-needed-count]');
    if (needed) needed.textContent = String(todo);
    const neededToggle = document.querySelector('[data-needed-only]');
    const neededText = [...(neededToggle?.parentNode?.childNodes || [])]
      .find(node => node.nodeType === Node.TEXT_NODE && /only \(\d+\)/.test(node.textContent));
    if (neededText) neededText.textContent = neededText.textContent.replace(/only \(\d+\)/, `only (${todo})`);
  };

  const updateCounts = row => {
    const category = row.closest('.category');
    if (!category) return;
    const rows = [...category.querySelectorAll('[data-list-mutation-row]')];
    const open = rows.filter(item => item.dataset.status !== 'true').length;
    const count = category.querySelector('.category-count');
    if (count) {
      const todo = main.dataset.todoLabel || (main.dataset.listKind === 'shopping' ? 'wanted' : 'needed');
      const done = main.dataset.doneLabel || (main.dataset.listKind === 'shopping' ? 'owned' : 'stocked');
      count.textContent = open ? `${open} ${todo}` : `all ${done}`;
    }
    for (const button of category.querySelectorAll('[data-group-toggle]')) {
      const group = button.dataset.groupToggle;
      const amount = rows.filter(item => item.dataset.group === group).length;
      button.textContent = `${group === 'done' ? 'Completed' : 'Open'} (${amount})`;
    }
    const subgroup = row.closest('.subcategory');
    if (subgroup) {
      const subgroupRows = [...subgroup.querySelectorAll('[data-list-mutation-row]')];
      const remaining = subgroupRows.filter(item => item.dataset.status !== 'true').length;
      const subgroupCount = subgroup.querySelector('.subcategory-count');
      if (subgroupCount) {
        const word = main.dataset.listKind === 'shopping' ? 'wanted' : 'needed';
        subgroupCount.textContent = `${remaining} ${word} / ${subgroupRows.length}`;
      }
    }
  };

  // Move a row (and its attached search panel) into its Open / Completed group.
  const regroup = (row, active) => {
    const items = row.parentElement;
    if (!items || !items.querySelector('[data-group-toggle]')) return;
    const group = active ? 'done' : 'open';
    const panel = row.nextElementSibling?.matches('.search-panel') ? row.nextElementSibling : null;
    const groupNodes = name => [...items.children].filter(node => node.dataset.group === name);
    let button = items.querySelector(`[data-group-toggle="${group}"]`);
    if (!button) {
      button = document.createElement('button');
      button.className = 'group-toggle';
      button.type = 'button';
      button.dataset.groupToggle = group;
      button.setAttribute('aria-expanded', String(group === 'open'));
      button.addEventListener('click', () => {
        const collapsed = button.getAttribute('aria-expanded') === 'true';
        button.setAttribute('aria-expanded', String(!collapsed));
        for (const node of groupNodes(group)) node.classList.toggle('group-collapsed', collapsed);
      });
      // Open comes first, Completed last.
      if (group === 'open') items.prepend(button); else items.append(button);
    }
    const members = groupNodes(group).filter(node => node !== row && node !== panel);
    const anchor = members.length ? members[members.length - 1] : button;
    anchor.after(row);
    if (panel) row.after(panel);
    const collapsed = button.getAttribute('aria-expanded') !== 'true';
    row.classList.toggle('group-collapsed', collapsed);
    panel?.classList.toggle('group-collapsed', collapsed);
    if (panel) panel.dataset.group = group;
    const other = items.querySelector(`[data-group-toggle="${active ? 'open' : 'done'}"]`);
    if (other && !groupNodes(active ? 'open' : 'done').length) other.remove();
  };

  const applyItem = (row, item, action, data) => {
    if (action === 'toggle-favorite') {
      const active = Boolean(item.favorite);
      row.dataset.favorite = String(active);
      const button = row.querySelector('.favorite-btn');
      if (button) {
        button.classList.toggle('active', active);
        button.setAttribute('aria-pressed', String(active));
        button.textContent = active ? '★' : '☆';
      }
      updateSummary(data);
      return;
    }
    const active = Boolean(item[main.dataset.statusField]);
    row.dataset.status = String(active);
    row.dataset.needed = String(!active);
    row.dataset.group = active ? 'done' : 'open';
    if (action === 'toggle-item') regroup(row, active);
    const button = row.querySelector('.check-btn');
    const title = row.querySelector('.item-name, .item-title');
    if (main.dataset.listKind === 'groceries') {
      button?.classList.toggle('stocked', active);
      button?.classList.toggle('not-stocked', !active);
      if (button) {
        button.textContent = active ? '✓' : '';
        button.title = active ? 'Mark as needed' : 'Mark as stocked';
      }
      title?.classList.toggle('stocked', active);
      title?.classList.toggle('not-stocked', !active);
    } else if (main.dataset.listKind === 'shopping') {
      button?.classList.toggle('owned', active);
      button?.classList.toggle('not-owned', !active);
      if (button) {
        button.textContent = active ? '✓' : '';
        button.title = active ? 'Mark as wanted' : 'Mark as owned';
      }
      title?.classList.toggle('owned', active);
      title?.classList.toggle('not-owned', !active);
    } else {
      button?.classList.toggle('done', active);
      title?.classList.toggle('done', active);
    }
    updateCounts(row);
    updateSummary(data);
  };

  // Playback elsewhere can complete items (library watch hook); re-sync a tab left in the background.
  let hiddenAt = 0;
  document.addEventListener('visibilitychange', async () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (!hiddenAt || Date.now() - hiddenAt < 30000) return;
    hiddenAt = 0;
    try {
      const response = await fetch(main.dataset.listApi, { credentials: 'same-origin' });
      const result = await response.json();
      if (!response.ok || !result.ok) return;
      for (const row of main.querySelectorAll('[data-list-mutation-row]')) {
        const item = canonicalItem(result.data, { category: row.dataset.category, item: row.dataset.item });
        if (item && Boolean(item[main.dataset.statusField]) !== (row.dataset.status === 'true')) {
          applyItem(row, item, 'toggle-item', result.data);
        }
      }
    } catch (_) { /* stale until the next visit */ }
  });

  document.addEventListener('submit', async event => {
    const form = event.target.closest('form[data-list-mutation]');
    if (!form || !main.contains(form)) return;
    event.preventDefault();
    const action = form.dataset.listMutation;
    const row = form.closest('[data-list-mutation-row]');
    if (!row || form.dataset.busy === 'true') return;
    const fields = new FormData(form);
    const body = {
      category: fields.get('category') || row.dataset.category,
      item: fields.get('item') || row.dataset.item,
    };
    if (fields.get('repo')) body.repo = fields.get('repo');
    form.dataset.busy = 'true';
    const button = event.submitter || form.querySelector('button');
    if (button) button.disabled = true;
    try {
      const response = await fetch(`${main.dataset.listApi}/${action}`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': fields.get('csrf_token') || '',
        },
        body: JSON.stringify(body),
      });
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error(result.error || `HTTP ${response.status}`);
      if (action === 'delete-item') {
        const category = row.closest('.category');
        const attachedPanel = row.nextElementSibling?.matches('.search-panel')
          ? row.nextElementSibling
          : null;
        row.remove();
        attachedPanel?.remove();
        const survivor = category?.querySelector('[data-list-mutation-row]');
        if (survivor) updateCounts(survivor);
        updateSummary(result.data);
      } else {
        const item = canonicalItem(result.data, body);
        if (!item) throw new Error('canonical item missing from response');
        applyItem(row, item, action, result.data);
      }
    } catch (error) {
      flash(`Could not update the list: ${error.message}`);
    } finally {
      form.dataset.busy = 'false';
      if (button && document.contains(button)) button.disabled = false;
    }
  });
});
