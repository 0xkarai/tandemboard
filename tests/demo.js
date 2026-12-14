// Run in the browser console on docs/demo.html. Reload afterwards to restore the demo.
(() => {
  const find = selector => document.querySelector(selector);
  const count = selector => document.querySelectorAll(selector).length;
  function check(condition, message) {
    if (!condition) throw new Error(message);
  }
  function change(selector, value) {
    const field = find(selector);
    field.value = value;
    field.dispatchEvent(new Event('input', {bubbles:true}));
    field.dispatchEvent(new Event('change', {bubbles:true}));
  }

  const initial = count('.card');
  const waiting = Number(find('[data-view=inbox] .count').textContent);
  check(initial > 0 && count('.lane') === 4, 'Initial board');
  const first = find('[data-stage=backlog] .card');
  const target = find('[data-stage=working]');
  const start = new Event('dragstart', {bubbles:true});
  start.dataTransfer = {setData() {}};
  first.dispatchEvent(start);
  target.dispatchEvent(new Event('drop', {bubbles:true}));
  check(find(`[data-stage=working] [data-id="${first.dataset.id}"]`), 'Drag to another column');
  find('header [data-add]').click();
  change('[name=title]', 'Demo <em>test</em>');
  change('[name=stage]', 'review');
  change('[name=person]', 'codex');
  find('dialog .primary').click();
  check(count('.card') === initial + 1 && !find('.card em'), 'New card with literal markup');
  check(Number(find('[data-view=inbox] .count').textContent) === waiting + 1, 'Waiting count');
  change('input[type=search]', 'Demo <em>');
  check(count('.card') === 1, 'Title search');
  change('.filter select', 'human');
  check(find('.empty'), 'Empty result');
  find('[data-action=clear]').click();
  find('[data-view=inbox]').click();
  check(count('.row-link') === waiting + 1, 'Reviews across projects');
  find('.row-link').click();
  change('[name=stage]', 'done');
  find('dialog .primary').click();
  check(count('.row-link') === waiting, 'Resolved review');
  find('[data-project=Orbit]').click();
  check(!find('[data-id^="ATL-"]'), 'Project filter');
  find('[data-project=Atlas]').click();
  check(find('[data-stage=done] .task-title').textContent === 'Demo <em>test</em>', 'Changed status');
  find('[data-mode=list]').click();
  check(count('.row-link') === initial + 1, 'List view');
  find('[data-view=layers]').click();
  check(count('.row-link') === initial + 1, 'Epic groups');
  const lang = document.documentElement.lang;
  find('[data-action=language]').click();
  check(document.documentElement.lang !== lang, 'Language switch');
  const dark = document.documentElement.classList.contains('dark');
  find('[data-action=theme]').click();
  check(document.documentElement.classList.contains('dark') !== dark, 'Theme switch');
  find('[data-view=agents]').click();
  check(count('.session') === 2 && find('[data-view=agents] .count').textContent === '2', 'Running sessions');
  find('.session').click();
  change('[name=stage]', 'review');
  find('dialog .primary').click();
  check(count('.session') === 1 && find('[data-view=agents] .count').textContent === '1', 'Finished session');
  find('[data-sessions=history]').click();
  check(find('.session').dataset.id === 'ATL-43', 'Last session in history');
  find('[data-project=Relay]').click();
  check(count('.session') === 1 && find('.session').dataset.id === 'RLY-8', 'Sessions scoped to project');
  find('[data-sessions=history]').click();
  check(find('.sessions .empty'), 'Empty history');
  find('[data-view=board]').click();
  find('header [data-action=menu]').click();
  check(document.body.classList.contains('menu'), 'Open mobile menu');
  find('aside [data-action=menu]').click();
  check(!document.body.classList.contains('menu'), 'Close mobile menu');
  return 'Demo checks passed';
})();
