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

const frozenTime = new Date('2026-01-04T12:00:00').getTime();
class FixedDate extends Date { static now() { return frozenTime; } }

async function run({ pins = [], status = 200, payload, networkError, badJSON, kind = 'home', codingHref } = {}) {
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
const literalTitle = '<img src=x onerror=alert(1)> & "text"';
const pins = [
  pin('undated'),
  { ...pin('foreign', '2026-01-04'), url: 'https://elsewhere.test/pin/' },
  { ...pin('first dated', '2026-01-03', 'code'), title: literalTitle, description: '<script>literal</script>' },
  pin('later dated', '2026-01-04', 'people'),
  pin('other access', null, 'unknown'),
  ...Array.from({ length: 9 }, (_, index) => pin('extra-' + index)),
  { ...pin('lookalike'), url: board + '.evil/pin/' },
  { ...pin('root only'), url: board },
  { ...pin('javascript'), url: 'javascript:alert(1)' },
  { url: 42 }, {}, null
];
const rendered = await run({ pins });
assert.deepEqual(rendered.calls, [[board + '/_host/pins.json']], 'Plain fetch: no options, headers, credentials or version query');
const [list] = rendered.content.children;
assert.equal(list.tagName, 'ol');
assert.equal(list.className, 'post-list tight');
const expected = pins.filter(value => value && typeof value.url === 'string' && value.url.startsWith(board + '/'));
assert.equal(list.children.length, 13, 'Every valid pin renders, without the old eight-row cap');
assert.deepEqual(list.children.map(row => row.children[0].href), expected.map(value => value.url));
for (const [index, row] of list.children.entries()) {
  assert.equal(row.tagName, 'li');
  const [link] = row.children;
  assert.equal(link.tagName, 'a');
  assert.deepEqual(link.children.map(child => child.className), ['pl-date', 'pl-title', 'pl-tag']);
  assert.equal(link.title, expected[index].description);
  assert.equal(link.children[1].textContent, expected[index].title);
  assert.equal(link.children[1].children.length, 0, 'Markup remains literal text');
}
assert.equal(list.children[0].children[0].children[0].textContent, '');
assert.equal(list.children[1].children[0].children[0].textContent, '2026.01.03');
assert.deepEqual(list.children.slice(0, 4).map(row => row.children[0].children[2].textContent), ['→', 'private', 'private', 'private']);
assert.equal(rendered.hero.textContent, ' · LAST ENTRY YESTERDAY', 'First accepted dated pin supplies the age, in listing order');
console.log('PASS: all rows in board order, dates, literal title/description, access tags, foreign and invalid URL filtering, first dated hero age, plain fetch');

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
for (const pins of [[], [pin('undated')], [{ ...pin('foreign', '2026-01-03'), url: 'https://elsewhere.test/' }]]) {
  const result = await run({ pins });
  assert.equal(result.content.children[0].tagName, 'ol');
  assert.equal(result.hero.textContent, '');
}
console.log('PASS: empty, undated and all-filtered listings succeed with an empty hero');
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
