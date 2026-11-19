import { readFileSync } from 'node:fs';
import { beforeEach, expect, test, vi } from 'vitest';

const script = 'src/static/js/demo-analytics.js';
const endpoint = 'https://analytics.example.org/api/send';

function run(markup) {
  document.body.innerHTML = markup;
  window.eval(readFileSync(script, 'utf8'));
}

beforeEach(() => {
  document.head.innerHTML = '';
  document.body.innerHTML = '';
  document.cookie = 'umami_public_optout=; path=/; max-age=0';
  document.cookie = 'umami_demo_denied=; path=/; max-age=0';
  window.localStorage.clear();
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }));
});

test('reports a confirmed entry once to the public site with the selection URL', () => {
  run(`<span data-demo-analytics data-src="https://analytics.example.org/main.js" data-site="public-id"
    data-scenario="kontaktladen" data-role="staff"></span>`);
  window.eval(readFileSync(script, 'utf8'));
  expect(fetch).toHaveBeenCalledTimes(1);
  const [url, options] = fetch.mock.calls[0];
  expect(String(url)).toBe(endpoint);
  expect(options.credentials).toBe('omit');
  expect(JSON.parse(options.body)).toMatchObject({ type: 'event', payload: {
    website: 'public-id', url: '/demo/', name: 'demo-gestartet', data: { szenario: 'kontaktladen', rolle: 'staff' },
  }});
});

test('public opt-out survives storage clearing and suppresses conversion and page tracking', () => {
  run('<button data-demo-public-toggle>Opt out</button>');
  document.querySelector('button').click();
  window.localStorage.clear();
  run('<span data-demo-analytics data-src="https://analytics.example.org/main.js" data-site="public-id"></span>');
  expect(document.head.querySelector('script')).toBeNull();
  run(`<span data-demo-analytics data-src="https://analytics.example.org/main.js" data-site="public-id"
    data-scenario="kontaktladen" data-role="staff"></span>`);
  expect(fetch).not.toHaveBeenCalled();
  expect(document.cookie).not.toContain('umami_demo_denied');
});

test('carries forward the previous public opt-out without blocking app consent', () => {
  window.localStorage.setItem('umami.disabled', '1');
  run('<span data-demo-analytics data-src="https://analytics.example.org/main.js" data-site="public-id"></span>');
  expect(document.cookie).toContain('umami_public_optout=1');
  expect(window.localStorage.getItem('umami.disabled')).toBeNull();
  expect(document.head.querySelector('script')).toBeNull();
});

test('withdrawal preserves only the demo denial after browser storage clearing', () => {
  run('<button data-demo-withdraw>Withdraw</button>');
  document.querySelector('button').click();
  window.localStorage.clear();
  expect(document.cookie).toContain('umami_demo_denied=1');
  expect(document.cookie).not.toContain('umami_public_optout');
});
