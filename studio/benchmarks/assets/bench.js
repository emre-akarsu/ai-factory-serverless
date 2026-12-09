'use strict';
(() => {
  const one = (selector) => document.querySelector(selector);
  const all = (selector) => Array.from(document.querySelectorAll(selector));
  const nav = one('#sidebar');
  const menu = one('#nav-toggle');
  function setMenu(open) {
    nav.classList.toggle('open', open);
    menu.setAttribute('aria-expanded', String(open));
  }
  menu.addEventListener('click', () => setMenu(!nav.classList.contains('open')));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && nav.classList.contains('open')) {
      setMenu(false);
      menu.focus();
    }
    if (event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey &&
        !['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName) && one('#search')) {
      event.preventDefault();
      one('#search').focus();
    }
  });

  if (document.body.dataset.page === 'overview') {
    const rows = all('[data-report]');
    const group = one('#group-filter');
    const outcome = one('#report-filter');
    const search = one('#search');
    const requestedGroup = new URLSearchParams(location.search).get('group');
    if (Array.from(group.options).some(option => option.value === requestedGroup)) group.value = requestedGroup;
    function filter() {
      const term = search.value.trim().toLocaleLowerCase();
      let visible = 0;
      for (const row of rows) {
        const match = (!group.value || row.dataset.group === group.value) &&
          (!outcome.value || (outcome.value === 'unknown' ? row.dataset.unscored === '1' : row.dataset.status === outcome.value)) &&
          row.textContent.toLocaleLowerCase().includes(term);
        row.hidden = !match;
        if (match) visible++;
      }
      one('#row-count').textContent = visible + ' of ' + rows.length + ' benchmarks';
      one('#no-results').hidden = visible !== 0;
    }
    search.addEventListener('input', filter);
    group.addEventListener('change', filter);
    outcome.addEventListener('change', filter);
    one('#clear-filters').addEventListener('click', () => {
      search.value = ''; group.value = ''; outcome.value = '';
      filter(); search.focus();
    });
    all('[data-group-select]').forEach(button => button.addEventListener('click', () => {
      group.value = button.dataset.groupSelect;
      search.value = ''; outcome.value = ''; filter();
      one('#inventory').scrollIntoView({block: 'start'}); group.focus({preventScroll:true});
    }));
    all('[data-scale]').forEach(button => button.addEventListener('click', () => {
      const share = button.dataset.scale === 'rate';
      one('#group-chart').classList.toggle('share', share);
      one('#chart-caption').textContent = share ?
        'Each bar spans its group. Labels show the scored pass rate.' : 'Bar length shows case count.';
      all('[data-scale]').forEach(b => b.setAttribute('aria-pressed',String(b === button)));
      all('[data-cases]').forEach(el => {el.textContent = share ? el.dataset.rate : el.dataset.cases;});
    }));
    filter();
    if (requestedGroup && group.value) one('#inventory').scrollIntoView({block:'start'});
  } else {
    const buttons = all('[data-case-filter]');
    const cases = all('.case');
    const tiles = all('[data-case-link]');
    function filterCases(status) {
      let visible = 0;
      buttons.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.caseFilter === status)));
      cases.forEach(el => {
        el.hidden = status !== 'all' && el.dataset.status !== status;
        if (!el.hidden) visible++;
      });
      tiles.forEach(el => { el.hidden = status !== 'all' && el.dataset.status !== status; });
      one('#visible-cases').textContent = visible + ' of ' + cases.length + ' cases visible';
      one('#no-cases').hidden = visible !== 0;
    }
    buttons.forEach(b => b.addEventListener('click', () => filterCases(b.dataset.caseFilter)));
    function reveal(id) {
      if (!/^case-[1-9]\d*$/.test(id)) return;
      const entry = document.getElementById(id);
      if (!entry) return;
      if (entry.hidden) filterCases('all');
      entry.open = true;
      entry.querySelector('summary').focus({preventScroll:true});
      entry.scrollIntoView({block:'nearest'});
    }
    tiles.forEach(tile => tile.addEventListener('click', () => reveal('case-' + tile.dataset.caseLink)));
    window.addEventListener('hashchange', () => reveal(location.hash.slice(1)));
    reveal(location.hash.slice(1));
  }
})();
