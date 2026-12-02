import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const app = readFileSync(new URL('../js/app.js', import.meta.url), 'utf8');
const template = readFileSync(new URL('../templates/base.html', import.meta.url), 'utf8');
const board = 'https://example.test/board';
const fallbackText = 'The list comes from the board, which is open to visitors in the United States only.';

class Element {
  constructor(tag, attributes = {}) {
    this.tagName = tag;
    this.attributes = { ...attributes };
    this.children = [];
    this.dataset = {};
    this.textContent = '';
    this.className = '';
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
  set href(value) { this.setAttribute('href', value); }
  get href() { return this.getAttribute('href'); }
  set title(value) { this.setAttribute('title', value); }
  get title() { return this.getAttribute('title'); }
  set innerHTML(value) {
    if (!this.allowClear || value !== '') throw new Error('Unexpected innerHTML write');
    this.children = [];
  }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = children; }
  querySelectorAll(selector) {
    const descendants = this.children.flatMap(child => [child, ...child.querySelectorAll('*')]);
    if (selector === '*') return descendants;
    if (selector === 'a[href]') return descendants.filter(child => child.tagName === 'a' && child.hasAttribute('href'));
    return [];
  }
  querySelector(selector) {
    if (selector === '[data-board-list]') return this.children.find(child => child.hasAttribute('data-board-list')) || null;
    return null;
  }
}

const noon = '2026-01-04T12:00:00';

async function run({ pins = [], status = 200, payload, networkError, badJSON, kind = 'home', codingHref, now = noon } = {}) {
  const frozenTime = new Date(now).getTime();
  class FixedDate extends Date { static now() { return frozenTime; } }
  const section = new Element('section', { 'data-board': board });
  const content = new Element('div', { 'data-board-list': '' });
  const fallback = new Element('p');
  fallback.textContent = fallbackText;
  content.appendChild(fallback);
  section.appendChild(content);
  const hero = new Element('span');
  const main = new Element('main', { 'data-page-kind': kind });
  const building = new Element('span');
  building.allowClear = true;
  const ids = { main, 'hero-last-entry': hero };
  if (codingHref) ids['now-val-building'] = building;
  const document = new Element('document');
  document.documentElement = new Element('html');
  document.createElement = tag => new Element(tag);
  document.getElementById = id => ids[id] || null;
  document.querySelector = selector => {
    if (selector === 'meta[name="build-id"]') return { content: 'test' };
    if (selector === 'main[data-page-kind="home"] section[data-board]') return kind === 'home' ? section : null;
    throw new Error('Unexpected selector: ' + selector);
  };
  const listeners = {};
  document.addEventListener = (name, listener) => { listeners[name] = listener; };
  const calls = [];
  const storage = { getItem: () => null, setItem: () => {} };
  vm.runInNewContext(app, {
    document,
    window: { matchMedia: () => ({ matches: false, addEventListener() {} }), location: { hostname: 'site.test' } },
    localStorage: storage,
    sessionStorage: storage,
    URL,
    Date: FixedDate,
    fetch: async (...args) => {
      calls.push(args);
      const url = args[0];
      if (url.startsWith('/')) {
        assert.ok(codingHref, 'Only the home board should fetch in this fixture');
        return { ok: true, json: async () => url.startsWith('/coding.json') ? { label: 'Building', href: codingHref } : {} };
      }
      if (networkError) throw new Error('offline');
      return { status, json: async () => {
        if (badJSON) return JSON.parse('{');
        return payload === undefined ? { pins } : payload;
      } };
    }
  });
  listeners.DOMContentLoaded();
  await new Promise(resolve => setImmediate(resolve));
  return { content, fallback, hero, calls, building };
}

const pin = (name, published = null, access = 'public') => ({
  name, url: board + '/' + name + '/', title: name, description: 'Description for ' + name, published, access
});

// What the home list shows: each heading with the rows of the list under it.
function groups(content) {
  const found = [];
  for (let index = 0; index < content.children.length; index += 2) {
    const [heading, list] = content.children.slice(index, index + 2);
    assert.equal(heading.tagName, 'h3');
    assert.equal(list.tagName, 'ol');
    assert.ok(list.className.split(' ').includes('post-list'), list.className);
    found.push([heading.textContent, list.children.map(row => {
      assert.equal(row.tagName, 'li');
      const [link] = row.children;
      assert.equal(link.tagName, 'a');
      const cell = name => link.children.find(child => child.className === name);
      return { link, date: cell('pl-date'), title: cell('pl-title').textContent, tag: cell('pl-tag').textContent };
    })]);
  }
  return found;
}
const titles = ([, rows]) => rows.map(row => row.title);

let failed = 0;
async function rule(label, check) {
  try {
    await check();
    console.log('PASS: ' + label);
  } catch (error) {
    failed += 1;
    console.log('FAIL: ' + label + '\n      ' + String(error.message).split('\n').join('\n      '));
  }
}

await rule('a pin with a published date is a post, one without is a page; Pages come first', async () => {
  const { content } = await run({ pins: [
    pin('a post', '2026-01-03'), pin('a page'), { ...pin('no published key'), published: undefined },
    { ...pin('not a date'), published: 'soon' }
  ] });
  assert.deepEqual(groups(content).map(group => [group[0], titles(group)]), [
    ['Pages', ['a page', 'no published key', 'not a date']],
    ['Posts', ['a post']]
  ]);
});

await rule('pages are in title order and posts newest first, whatever order the listing has', async () => {
  const { content } = await run({ pins: [
    pin('older', '2025-11-28'), pin('RPG Library'), pin('newest', '2026-01-02'), pin('The Map'),
    pin('same day, listed first', '2025-12-01'), pin('Résumé'), pin('same day, listed second', '2025-12-01'),
    pin('holiday games')
  ] });
  const [pages, posts] = groups(content);
  assert.deepEqual(titles(pages), ['holiday games', 'Résumé', 'RPG Library', 'The Map']);
  assert.deepEqual(titles(posts), ['newest', 'same day, listed first', 'same day, listed second', 'older']);
});

await rule('a restricted page sits among the others and is marked with what opens it', async () => {
  const { content } = await run({ pins: [
    pin('Delta'), pin('Charlie', null, 'people'), pin('Bravo', null, 'code'), pin('Alpha'),
    pin('Echo', null, 'something new'), pin('locked post', '2026-01-02', 'code'), pin('open post', '2026-01-01')
  ] });
  const [pages, posts] = groups(content);
  assert.deepEqual(pages[1].map(row => [row.title, row.tag]), [
    ['Alpha', '→'], ['Bravo', 'code needed'], ['Charlie', 'sign-in needed'], ['Delta', '→'], ['Echo', 'private']
  ]);
  assert.deepEqual(posts[1].map(row => [row.title, row.tag]), [['locked post', 'code needed'], ['open post', '→']]);
});

await rule('a page shows no date and a post shows its date', async () => {
  const { content } = await run({ pins: [pin('a page'), pin('a post', '2026-01-03')] });
  const [pages, posts] = groups(content);
  assert.deepEqual(pages[1][0].link.children.map(child => child.className), ['pl-title', 'pl-tag']);
  assert.equal(pages[1][0].date, undefined);
  assert.deepEqual(posts[1][0].link.children.map(child => child.className), ['pl-date', 'pl-title', 'pl-tag']);
  assert.equal(posts[1][0].date.textContent, '2026.01.03');
});

await rule('LAST ENTRY is the newest post not dated after today; pages do not count', async () => {
  const listed = [pin('a page'), pin('tomorrow', '2026-01-05'), pin('two days ago', '2026-01-02'), pin('older', '2026-01-01')];
  assert.equal((await run({ pins: listed })).hero.textContent, ' · LAST ENTRY 2D AGO');
  assert.equal((await run({ pins: [...listed, pin('today', '2026-01-04')] })).hero.textContent, ' · LAST ENTRY TODAY');
  assert.equal((await run({ pins: [pin('a page'), pin('tomorrow', '2026-01-05')] })).hero.textContent, '');
  const [, posts] = groups((await run({ pins: listed })).content);
  assert.deepEqual(titles(posts), ['tomorrow', 'two days ago', 'older'], 'A future post is still listed');
});

await rule("today is the date where the visitor is, not the date in UTC", async () => {
  const zone = process.env.TZ;
  try {
    // 23:30 west of Greenwich: UTC is already on the 5th.
    process.env.TZ = 'Etc/GMT+8';
    const west = await run({ now: '2026-01-04T23:30:00', pins: [pin('the 5th', '2026-01-05'), pin('the 3rd', '2026-01-03')] });
    assert.equal(west.hero.textContent, ' · LAST ENTRY YESTERDAY');
    // 00:30 east of Greenwich: UTC is still on the 4th.
    process.env.TZ = 'Etc/GMT-9';
    const east = await run({ now: '2026-01-05T00:30:00', pins: [pin('the 5th', '2026-01-05'), pin('the 3rd', '2026-01-03')] });
    assert.equal(east.hero.textContent, ' · LAST ENTRY TODAY');
  } finally {
    if (zone === undefined) delete process.env.TZ; else process.env.TZ = zone;
  }
});

await rule('a group with nothing in it shows no heading', async () => {
  assert.deepEqual(groups((await run({ pins: [pin('a post', '2026-01-03')] })).content).map(group => group[0]), ['Posts']);
  const pagesOnly = await run({ pins: [pin('a page')] });
  assert.deepEqual(groups(pagesOnly.content).map(group => group[0]), ['Pages']);
  assert.equal(pagesOnly.hero.textContent, '');
  for (const pins of [[], [{ ...pin('foreign', '2026-01-03'), url: 'https://elsewhere.test/' }]]) {
    const empty = await run({ pins });
    assert.deepEqual(empty.content.children, []);
    assert.equal(empty.hero.textContent, '');
  }
});

await rule('only addresses on the board are listed, as literal text, from one plain fetch', async () => {
  const literalTitle = '<img src=x onerror=alert(1)> & "text"';
  const pins = [
    pin('undated'),
    { ...pin('foreign', '2026-01-04'), url: 'https://elsewhere.test/pin/' },
    { ...pin('dated'), published: '2026-01-03', title: literalTitle, description: '<script>literal</script>' },
    ...Array.from({ length: 9 }, (_, index) => pin('extra-' + index)),
    { ...pin('lookalike'), url: board + '.evil/pin/' },
    { ...pin('root only'), url: board },
    { ...pin('javascript'), url: 'javascript:alert(1)' },
    { url: 42 }, {}, null
  ];
  const rendered = await run({ pins });
  assert.deepEqual(rendered.calls, [[board + '/_host/pins.json']], 'Plain fetch: no options, headers, credentials or version query');
  const rows = groups(rendered.content).flatMap(group => group[1]);
  const expected = pins.filter(value => value && typeof value.url === 'string' && value.url.startsWith(board + '/'));
  assert.equal(rows.length, 11, 'Every valid pin renders, without the old eight-row cap');
  assert.deepEqual(rows.map(row => row.link.href).sort(), expected.map(value => value.url).sort());
  for (const row of rows) {
    const source = expected.find(value => value.url === row.link.href);
    assert.equal(row.link.title, source.description);
    assert.equal(row.title, source.title);
    assert.equal(row.link.querySelectorAll('*').length, row.link.children.length, 'Markup remains literal text');
  }
});

for (const [label, options] of [
  ['HTTP 403', { status: 403 }], ['HTTP 500', { status: 500 }], ['HTTP 201', { status: 201 }],
  ['HTTP 204', { status: 204 }], ['network error', { networkError: true }], ['malformed JSON', { badJSON: true }],
  ['null JSON', { payload: null }], ['missing pins', { payload: {} }], ['non-array pins', { payload: { pins: {} } }]
]) {
  const result = await run(options);
  assert.deepEqual(result.content.children, [result.fallback], label);
  assert.equal(result.fallback.textContent, fallbackText, label);
  assert.equal(result.hero.textContent, '', label);
  console.log('PASS: ' + label + ' preserves the fallback and empty hero');
}
for (const kind of ['project', 'projects', 'resume', 'error']) {
  const result = await run({ kind });
  assert.equal(result.calls.length, 0);
  assert.deepEqual(result.content.children, [result.fallback]);
}
console.log('PASS: no board fetch on other page kinds');

const redirectScript = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)]
  .map(match => match[1]).find(script => script.includes('routePathFromHash'));
for (const hash of ['#blog', '#/blog', '#/blog/', '#blog:', '#blog:anything', '#/blog:anything', '#post/anything', '#/post/anything/']) {
  let destination;
  vm.runInNewContext(redirectScript, { window: { location: { hash, search: '?kept=1', replace: path => { destination = path; } } } });
  assert.equal(destination, '/?kept=1', hash);
  const result = await run({ kind: 'project', codingHref: hash });
  assert.equal(result.building.children[0].href, '/', hash);
}
const projectLink = await run({ kind: 'project', codingHref: '#/projects/asha' });
assert.equal(projectLink.building.children[0].href, '/projects/asha/');
console.log('PASS: template redirects and app hash normalization send retired routes home and preserve project routes');
if (failed) process.exitCode = 1;
