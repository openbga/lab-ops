() => {
  const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const parse = css => {
    ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = '#000'; ctx.fillStyle = css; ctx.fillRect(0, 0, 1, 1);
    const d = ctx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255];
  };
  const background = el => {
    const chain = []; for (let n = el; n; n = n.parentElement) chain.unshift(n);
    let out = [255, 255, 255];
    for (const n of chain) {
      const [r, g, b, a] = parse(getComputedStyle(n).backgroundColor);
      if (a > 0) out = [r * a + out[0] * (1 - a), g * a + out[1] * (1 - a), b * a + out[2] * (1 - a)];
    }
    return out.map(Math.round);
  };
  const find = selector => [...document.querySelectorAll(selector)].find(e => e.offsetParent !== null);
  // A pair is one or more (foreground, background) candidates; the check passes if any meets it.
  const text = (selector, minimum) => {
    const el = find(selector);
    return el && {candidates: [[parse(getComputedStyle(el).color).slice(0, 3), background(el)]], minimum};
  };
  // A form control is identifiable by its border or by its fill against the surroundings.
  const control = (selector, minimum) => {
    const el = find(selector);
    if (!el) return null;
    const surround = background(el.parentElement), style = getComputedStyle(el);
    return {candidates: [[parse(style.borderTopColor).slice(0, 3), surround],
                         [background(el), surround]], minimum};
  };
  const fill = selector => {
    const el = find(selector);
    return el && {candidates: [[background(el), background(el.parentElement)]], minimum: 3};
  };
  const pairs = {
    'page title': text('.vr-page-title', 4.5),
    'table link': text('table a.vr-row-link', 4.5),
    'table cell text': text('table td', 4.5),
    'muted text': text('.vr-muted', 4.5),
    'primary button': text('.btn-primary', 4.5),
    'navigation link': text('.vr-sidenav a:not([aria-current])', 4.5),
    'menu search': control('#vr-menu-search', 3),
    'selected section text': text('.vr-menu-sections [aria-pressed=true]', 4.5),
    'selected section fill': fill('.vr-menu-sections [aria-pressed=true]'),
    'pin control': text('.vr-menu-pin', 3),
    'navigation heading': text('.vr-nav-heading', 4.5),
    'navigation drawer title': text('.vr-sidenav .offcanvas-title', 4.5),
    'navigation toggle': text('.vr-nav-toggle, .vr-nav-close', 4.5),
    'current destination': text('.vr-sidenav a[aria-current]', 4.5),
    'current destination fill': fill('.vr-sidenav a[aria-current]'),
    'context heading': text('.vr-context-title, .vr-context .vr-sheet-title', 4.5),
    'context link': text('.vr-context a:not([aria-current])', 4.5),
    'current context': text('.vr-context a[aria-current]', 4.5),
    'current context fill': fill('.vr-context a[aria-current]'),
    'context count': text('.vr-context .vr-navlink-count, .vr-view-menu .dropdown-item > span:last-child', 4.5),
    'status text': text('.vr-status', 4.5),
    'search input': control('#vr-lookup-q', 3),
    'picker control': control('.ts-wrapper .ts-control', 3),
    'picker item': text('.ts-control .item', 4.5),
    'picker option': text('.ts-dropdown .option', 4.5),
    'filter control': control('main .form-control, main .form-select', 3),
  };
  for (const key of Object.keys(pairs)) if (!pairs[key]) delete pairs[key];
  pairs['body text'] = {candidates: [[parse(getComputedStyle(document.body).color).slice(0, 3),
                                      background(document.body)]], minimum: 4.5};
  return {scheme: document.documentElement.getAttribute('data-bs-theme'), pairs};
}
