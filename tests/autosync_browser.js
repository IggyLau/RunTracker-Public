'use strict';

// Tiny DOM/event harness: tests the shipped inline script without jsdom or browser dependencies.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('app/modules/running/templates/base.html', 'utf8');
const match = html.match(/<script>\n\/\/ Sync Garmin and Google[\s\S]*?<\/script>/);
assert(match, 'autosync script not found in base.html');
const source = match[0]
  .replace(/^<script>\n/, '')
  .replace(/<\/script>$/, '')
  .replace('{{ data_version|tojson }}', JSON.stringify('drawn-version'));

class Events {
  constructor() { this.listeners = {}; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  dispatch(name, event = {}) { for (const fn of this.listeners[name] || []) fn(event); }
}

class Element {
  constructor(tag = 'span') { this.tagName = tag; this._text = ''; this.children = []; this.href = ''; }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() {
    return this._text + this.children.map((child) => typeof child === 'string' ? child : child.textContent).join('');
  }
  append(...children) { this.children.push(...children); }
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

function page() {
  const win = new Events();
  const document = new Events();
  document.visibilityState = 'visible';
  const out = new Element();
  const lastSync = new Element();
  document.getElementById = (id) => id === 'autosync' ? out : id === 'ls' ? lastSync : null;
  document.createElement = (tag) => new Element(tag);

  const requests = [];
  const fetch = (url, options) => {
    const pending = deferred();
    requests.push({url, options, pending});
    return pending.promise;
  };
  let reloads = 0;
  let now = 100000;
  const stored = new Map();
  const location = {pathname: '/running/week', search: '?n=4', reload() { reloads += 1; }};
  const context = {
    document, fetch, location,
    sessionStorage: {getItem: (key) => stored.get(key) || null, setItem: (key, value) => stored.set(key, String(value))},
    Date: class extends Date { static now() { return now; } },
    addEventListener: win.addEventListener.bind(win),
    console,
  };
  vm.runInNewContext(source, context, {filename: 'base.html autosync script'});
  return {
    win, document, out, lastSync, requests, location, stored,
    get reloads() { return reloads; },
    advance(ms) { now += ms; },
  };
}

function response(data, ok = true, status = 200) {
  return {ok, status, json: () => Promise.resolve(data)};
}
async function settle() {
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
}
async function answer(p, data) {
  p.requests[p.requests.length - 1].pending.resolve(response(data));
  await settle();
}
function statusLink(p) { return p.out.children.find((item) => item instanceof Element); }

(async function run() {
  // A direct attempt is required because pageshow may have fired before this script registered.
  let p = page();
  assert.equal(p.requests.length, 1, 'initial rendered page must sync without waiting for pageshow');
  assert.deepEqual(
    {url: p.requests[0].url, method: p.requests[0].options.method, credentials: p.requests[0].options.credentials},
    {url: '/autosync', method: 'POST', credentials: 'same-origin'},
  );

  // Busy and hidden states suppress overlap; pageshow and becoming visible retry.
  p.win.dispatch('pageshow', {persisted: true});
  assert.equal(p.requests.length, 1, 'bfcache pageshow must not overlap an active request');
  await answer(p, {version: 'drawn-version', garmin: 'ok', google: 'ok'});
  assert.match(p.out.textContent, /Synced/);
  p.document.visibilityState = 'hidden';
  p.document.dispatch('visibilitychange');
  p.win.dispatch('pageshow', {persisted: true});
  assert.equal(p.requests.length, 1, 'hidden pages must not sync');
  p.document.visibilityState = 'visible';
  p.document.dispatch('visibilitychange');
  assert.equal(p.requests.length, 2, 'returning to visible must retry (server applies cooldown)');
  await answer(p, {version: 'drawn-version', garmin: 'ok', google: 'ok'});
  p.win.dispatch('pageshow', {persisted: true});
  assert.equal(p.requests.length, 3, 'bfcache pageshow must retry when idle');
  await answer(p, {version: 'drawn-version', garmin: 'ok', google: 'ok'});

  // New data reloads once. A second change inside the loop guard offers a manual refresh.
  p = page();
  await answer(p, {version: 'new-version', garmin: 'ok', google: 'ok'});
  assert.equal(p.reloads, 1);
  p.win.dispatch('pageshow', {persisted: true});
  await answer(p, {version: 'another-version', garmin: 'ok', google: 'ok'});
  assert.equal(p.reloads, 1, 'recent reload marker must prevent a reload loop');
  assert.equal(statusLink(p).textContent, 'New data. Refresh');
  assert.equal(statusLink(p).href, '/running/week?n=4');

  // Interaction also turns an automatic reload into a visible manual action.
  p = page();
  p.win.dispatch('click');
  await answer(p, {version: 'new-version', garmin: 'ok', google: 'ok'});
  assert.equal(p.reloads, 0);
  assert.equal(statusLink(p).textContent, 'New data. Refresh');

  // Per-source failures, reconnect guidance, and request errors remain visible.
  p = page();
  await answer(p, {version: 'drawn-version', garmin: 'failed', google: 'ok'});
  assert.match(p.out.textContent, /Garmin sync failed/);
  p.win.dispatch('pageshow');
  await answer(p, {version: 'drawn-version', garmin: 'failed', google: 'reconnect'});
  assert.match(statusLink(p).textContent, /Google login expired\. Reconnect/);
  assert.equal(statusLink(p).href, '/health/');
  p.win.dispatch('pageshow');
  p.requests[p.requests.length - 1].pending.reject(new Error('offline'));
  await settle();
  assert.match(p.out.textContent, /Sync failed/);

  console.log('autosync browser behavior: ok');
})().catch((error) => { console.error(error); process.exitCode = 1; });
