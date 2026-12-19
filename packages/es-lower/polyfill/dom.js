// eslower DOM shims for WebKit 534 (ES5 only). Each one is feature-detected.
(function (w) {
  var d = w.document;
  if (!d) return;
  var EP = w.Element && w.Element.prototype;

  // Event / CustomEvent constructors
  function mkEvent(kind) {
    return function (type, init) {
      init = init || {};
      var e = d.createEvent(kind === 'CustomEvent' ? 'CustomEvent' : 'Event');
      if (kind === 'CustomEvent')
        e.initCustomEvent(type, !!init.bubbles, !!init.cancelable, init.detail === undefined ? null : init.detail);
      else
        e.initEvent(type, !!init.bubbles, !!init.cancelable);
      return e;
    };
  }
  try { new w.CustomEvent('x'); } catch (e) {
    var CE = mkEvent('CustomEvent');
    if (w.Event) CE.prototype = w.Event.prototype;
    w.CustomEvent = CE;
  }
  try { new w.Event('x'); } catch (e) {
    var Orig = w.Event, EV = mkEvent('Event');
    if (Orig) {
      EV.prototype = Orig.prototype;
      for (var k in Orig) try { EV[k] = Orig[k]; } catch (e2) {}
    }
    w.Event = EV;
  }

  if (EP) {
    if (!EP.matches)
      EP.matches = EP.webkitMatchesSelector || function (s) {
        var m = (this.ownerDocument || d).querySelectorAll(s), i = m.length;
        while (--i >= 0 && m[i] !== this) {}
        return i > -1;
      };
    if (!EP.closest)
      EP.closest = function (s) {
        var el = this;
        while (el && el.nodeType === 1) { if (el.matches(s)) return el; el = el.parentNode; }
        return null;
      };
    if (!EP.toggleAttribute)
      EP.toggleAttribute = function (n, force) {
        var has = this.hasAttribute(n);
        if (force === undefined) force = !has;
        if (force) { if (!has) this.setAttribute(n, ''); } else if (has) this.removeAttribute(n);
        return force;
      };
  }

  // ChildNode / ParentNode convenience methods
  function toNode(args) {
    if (args.length === 1) return typeof args[0] === 'string' ? d.createTextNode(args[0]) : args[0];
    var f = d.createDocumentFragment();
    for (var i = 0; i < args.length; i++)
      f.appendChild(typeof args[i] === 'string' ? d.createTextNode(args[i]) : args[i]);
    return f;
  }
  var protos = [w.Element, w.CharacterData, w.DocumentType, w.DocumentFragment, w.Document];
  for (var p = 0; p < protos.length; p++) {
    var P = protos[p] && protos[p].prototype;
    if (!P) continue;
    if (protos[p] !== w.DocumentFragment && protos[p] !== w.Document) {
      if (!P.remove) P.remove = function () { if (this.parentNode) this.parentNode.removeChild(this); };
      if (!P.before) P.before = function () { if (this.parentNode) this.parentNode.insertBefore(toNode(arguments), this); };
      if (!P.after) P.after = function () { if (this.parentNode) this.parentNode.insertBefore(toNode(arguments), this.nextSibling); };
      if (!P.replaceWith) P.replaceWith = function () { if (this.parentNode) this.parentNode.replaceChild(toNode(arguments), this); };
    }
    if (protos[p] !== w.CharacterData && protos[p] !== w.DocumentType) {
      if (!P.append) P.append = function () { this.appendChild(toNode(arguments)); };
      if (!P.prepend) P.prepend = function () { this.insertBefore(toNode(arguments), this.firstChild); };
      if (!P.replaceChildren) P.replaceChildren = function () {
        while (this.lastChild) this.removeChild(this.lastChild);
        if (arguments.length) this.appendChild(toNode(arguments));
      };
    }
  }

  // requestAnimationFrame
  if (!w.requestAnimationFrame) {
    w.requestAnimationFrame = w.webkitRequestAnimationFrame && w.webkitRequestAnimationFrame.bind ?
      w.webkitRequestAnimationFrame.bind(w) : (function () {
        var last = 0;
        return function (cb) {
          var now = +new Date(), next = Math.max(last + 16, now);
          return setTimeout(function () { cb(last = next); }, next - now);
        };
      })();
    w.cancelAnimationFrame = w.webkitCancelAnimationFrame || w.webkitCancelRequestAnimationFrame ||
      function (id) { clearTimeout(id); };
  }

  // This WebKit is built without SVG and MathML. Frameworks test elements with
  // instanceof against these, which throws when the name is undefined; an
  // unrelated constructor makes the test false, which is the truth.
  var stubs = ['SVGElement', 'SVGSVGElement', 'MathMLElement', 'ShadowRoot'];
  for (var si = 0; si < stubs.length; si++)
    if (!w[stubs[si]]) w[stubs[si]] = function () { throw new TypeError('Illegal constructor'); };

  // performance: pages read performance.timing and performance.now(); an object
  // with only one of them is worse than none, so fill both in.
  var t0 = +new Date();
  if (!w.performance) w.performance = {};
  var perf = w.performance;
  if (!perf.now) perf.now = function () { return +new Date() - t0; };
  if (!perf.timing) {
    var tm = {}, names = ['navigationStart', 'fetchStart', 'domainLookupStart', 'domainLookupEnd',
      'connectStart', 'connectEnd', 'requestStart', 'responseStart', 'responseEnd', 'domLoading',
      'domInteractive', 'domContentLoadedEventStart', 'domContentLoadedEventEnd', 'domComplete',
      'loadEventStart', 'loadEventEnd'];
    for (var ni = 0; ni < names.length; ni++) tm[names[ni]] = t0;
    perf.timing = tm;
  }
  if (!perf.getEntriesByType) perf.getEntriesByType = function (type) {
    if (type !== 'navigation') return [];
    var t = perf.timing, e = { name: String(w.location), entryType: 'navigation', startTime: 0, type: 'navigate', duration: 0 };
    for (var k in t) if (typeof t[k] === 'number') e[k] = t[k] - t.navigationStart;
    return [e];
  };
  if (!perf.getEntriesByName) perf.getEntriesByName = function () { return []; };
  if (!perf.getEntries) perf.getEntries = function () { return []; };
  if (!perf.mark) perf.mark = function () {};
  if (!perf.measure) perf.measure = function () {};
  if (!perf.clearMarks) perf.clearMarks = function () {};
  if (!perf.clearMeasures) perf.clearMeasures = function () {};

  // Window / Document as constructor names (WebKit 534 calls them DOMWindow …)
  if (!w.Window && w.constructor) w.Window = w.constructor;

  // load / error events on <link rel=stylesheet>. WebKit 534 never fires them (they
  // came in WebKit 535), and loaders that are told the browser has them wait forever:
  // Facebook's CSSLoader, with loadEventSupported true for the KaiOS user agent,
  // never displayed its two-step verification page. Poll link.sheet, which appears
  // when the sheet has loaded, and fire the event once; a native event, if one ever
  // comes, marks the link done first.
  if (d.addEventListener && EP) (function () {
    var pending = [], timer = 0, KEY = '__eslLinkDone';
    var isSheet = function (n) { return n && n.nodeType === 1 && n.nodeName === 'LINK' && /(^|\s)stylesheet(\s|$)/i.test(n.rel || '') && n.href; };
    var fire = function (el, type) {
      el[KEY] = 1;
      try { var ev = d.createEvent('Event'); ev.initEvent(type, false, false); el.dispatchEvent(ev); } catch (e) {}
      var h = el['on' + type];
      if (typeof h === 'function' && !('on' + type in HTMLElement.prototype || 'on' + type in d.createElement('link'))) try { h.call(el); } catch (e) { setTimeout(function () { throw e; }, 0); }
    };
    var tick = function () {
      var keep = [], now = +new Date();
      for (var i = 0; i < pending.length; i++) {
        var p = pending[i], el = p.el;
        if (el[KEY]) continue;
        if (el.sheet) fire(el, 'load');
        else if (now - p.t > 20000) fire(el, 'error');
        else keep.push(p);
      }
      pending = keep;
      timer = pending.length ? setTimeout(tick, 50) : 0;
    };
    var watch = function (el) {
      if (!isSheet(el) || el[KEY] || el.__eslLinkWatch) return;
      el.__eslLinkWatch = 1;
      pending.push({ el: el, t: +new Date() });
      if (!timer) timer = setTimeout(tick, 50);
    };
    var watchTree = function (n) {
      if (!n || n.nodeType !== 1) return;
      if (n.nodeName === 'LINK') watch(n);
      else if (n.getElementsByTagName) { var l = n.getElementsByTagName('link'); for (var i = 0; i < l.length; i++) watch(l[i]); }
    };
    d.addEventListener('load', function (e) { var t = e.target; if (t && t.nodeName === 'LINK') t[KEY] = 1; }, true);
    d.addEventListener('error', function (e) { var t = e.target; if (t && t.nodeName === 'LINK') t[KEY] = 1; }, true);
    var NP = w.Node && Node.prototype;
    if (NP) {
      var wrap = function (name, idx) {
        var orig = NP[name];
        if (typeof orig !== 'function') return;
        NP[name] = function () { var r = orig.apply(this, arguments); try { watchTree(arguments[idx]); } catch (e) {} return r; };
      };
      wrap('appendChild', 0); wrap('insertBefore', 0); wrap('replaceChild', 0);
    }
    // Links the parser put in the page.
    var scan = function () { var l = d.getElementsByTagName('link'); for (var i = 0; i < l.length; i++) watch(l[i]); };
    scan();
    d.addEventListener('DOMContentLoaded', scan, false);
  })();

  // history.pushState / replaceState: the TouchPad browser has neither. Single-page
  // apps call them unguarded (Facebook's two-step verification renderer died on
  // replaceState, and React swallowed the error). Keep the state object for
  // history.state; apply a URL change only when it differs in the hash (a path
  // change would need a reload), and leave the address as it is otherwise.
  var H = w.history;
  if (H && typeof H.replaceState !== 'function') (function () {
    var cur = null;
    var go = function (url) {
      if (url == null) return;
      try {
        var a = d.createElement('a'); a.href = String(url);
        var here = location.href.replace(/#.*$/, ''), there = a.href.replace(/#.*$/, '');
        if (there === here && a.hash !== location.hash) location.hash = a.hash;
      } catch (e) {}
    };
    var def = function (name, fn) { try { Object.defineProperty(H, name, { configurable: true, writable: true, value: fn }); } catch (e) { H[name] = fn; } };
    def('replaceState', function replaceState(state, title, url) { cur = state === undefined ? null : state; go(url); });
    def('pushState', function pushState(state, title, url) { cur = state === undefined ? null : state; go(url); });
    if (!('state' in H)) try { Object.defineProperty(H, 'state', { configurable: true, get: function () { return cur; } }); } catch (e) {}
  })();

  // location.origin (WebKit 534 lacks it; Facebook's reCAPTCHA calls
  // location.origin.toString()).
  if (w.location && w.location.origin === undefined) {
    var originGet = function () { var l = this && this.protocol ? this : location; return l.protocol + '//' + l.host; };
    try { Object.defineProperty(w.location, 'origin', { configurable: true, get: originGet }); } catch (e) {}
    if (w.location.origin === undefined && w.Location && Location.prototype) try { Object.defineProperty(Location.prototype, 'origin', { configurable: true, get: originGet }); } catch (e) {}
  }

  // reportError: React 19 sends uncaught render errors here when it exists; rethrow
  // asynchronously so they reach window.onerror (and the shim's debug log).
  if (typeof w.reportError !== 'function') w.reportError = function reportError(e) { setTimeout(function () { throw e; }, 0); };

  // navigator.sendBeacon (analytics on Facebook and others call it unguarded): an
  // async POST, fire and forget.
  if (w.navigator && !w.navigator.sendBeacon && w.XMLHttpRequest) {
    try {
      Object.defineProperty(w.navigator, 'sendBeacon', { configurable: true, writable: true, value: function sendBeacon(url, data) {
        try { var x = new XMLHttpRequest(); x.open('POST', String(url), true); x.withCredentials = true; x.send(data == null ? null : data); return true; } catch (e) { return false; }
      } });
    } catch (e) {}
  }

  // dataset
  // DOMStringMap must be a function: pages test `el.dataset instanceof DOMStringMap`
  // (Facebook's loader does), and V8 throws when instanceof's right side is not one.
  if (typeof w.DOMStringMap !== 'function') {
    var nativeDs = d.createElement('i').dataset, DSM = function DOMStringMap() { throw new TypeError('Illegal constructor'); };
    if (nativeDs && Object.getPrototypeOf(nativeDs) !== Object.prototype) DSM.prototype = Object.getPrototypeOf(nativeDs);
    try { Object.defineProperty(w, 'DOMStringMap', { configurable: true, writable: true, value: DSM }); } catch (e) { w.DOMStringMap = DSM; }
  }
  if (EP && !('dataset' in d.createElement('i'))) {
    Object.defineProperty(EP, 'dataset', { configurable: true, get: function () {
      var el = this, ds = Object.create(w.DOMStringMap.prototype), a = el.attributes;
      var camel = function (n) { return n.slice(5).replace(/-([a-z])/g, function (m, c) { return c.toUpperCase(); }); };
      for (var i = 0; i < a.length; i++) if (/^data-/.test(a[i].name)) (function (attr) {
        Object.defineProperty(ds, camel(attr), { enumerable: true, configurable: true,
          get: function () { return el.getAttribute(attr); },
          set: function (v) { el.setAttribute(attr, String(v)); } });
      })(a[i].name);
      return ds;
    } });
  }

  // classList (WebKit 534.6 predates it)
  if (EP && !('classList' in d.createElement('i'))) {
    var TokenList = function (el) { this._el = el; };
    var tokens = function (el) { var c = (el.getAttribute('class') || '').replace(/^\s+|\s+$/g, ''); return c ? c.split(/\s+/) : []; };
    var setTokens = function (el, t) { el.setAttribute('class', t.join(' ')); };
    TokenList.prototype = {
      contains: function (c) { return tokens(this._el).indexOf(String(c)) >= 0; },
      add: function () { var t = tokens(this._el); for (var i = 0; i < arguments.length; i++) if (t.indexOf(String(arguments[i])) < 0) t.push(String(arguments[i])); setTokens(this._el, t); },
      remove: function () { var t = tokens(this._el), r = []; for (var i = 0; i < arguments.length; i++) r.push(String(arguments[i])); var o = []; for (var j = 0; j < t.length; j++) if (r.indexOf(t[j]) < 0) o.push(t[j]); setTokens(this._el, o); },
      toggle: function (c, force) { var has = this.contains(c); if (force === undefined) force = !has; if (force) this.add(c); else this.remove(c); return force; },
      replace: function (a, b) { if (!this.contains(a)) return false; var t = tokens(this._el); t[t.indexOf(String(a))] = String(b); setTokens(this._el, t); return true; },
      item: function (i) { return tokens(this._el)[i] || null; },
      toString: function () { return this._el.getAttribute('class') || ''; },
      forEach: function (f, th) { var t = tokens(this._el); for (var i = 0; i < t.length; i++) f.call(th, t[i], i, this); }
    };
    Object.defineProperty(TokenList.prototype, 'length', { get: function () { return tokens(this._el).length; } });
    Object.defineProperty(TokenList.prototype, 'value', { get: function () { return this.toString(); } });
    Object.defineProperty(EP, 'classList', { configurable: true, get: function () { return new TokenList(this); } });
  }

  // MutationObserver over DOM mutation events (childList, characterData) plus
  // wrapped setAttribute/removeAttribute (WebKit never had DOMAttrModified, so
  // attribute changes made by the HTML parser are not seen). Records are delivered
  // asynchronously, batched, like the real thing.
  if (!w.MutationObserver && !w.WebKitMutationObserver) {
    var observers = [];
    var deliver = function (mo) {
      mo._t = 0;
      var r = mo._q; mo._q = [];
      if (r.length) try { mo._cb.call(mo, r, mo); } catch (e) { setTimeout(function () { throw e; }, 0); }
    };
    var queue = function (rec, node) {
      for (var i = 0; i < observers.length; i++) {
        var mo = observers[i];
        for (var j = 0; j < mo._targets.length; j++) {
          var tg = mo._targets[j], o = tg.opts, n = node, hit = false;
          while (n) { if (n === tg.node) { hit = n === node || o.subtree; break; } n = n.parentNode; }
          if (!hit) continue;
          if (rec.type === 'childList' && !o.childList) continue;
          if (rec.type === 'characterData' && !o.characterData) continue;
          if (rec.type === 'attributes' && (!o.attributes || (o.attributeFilter && o.attributeFilter.indexOf(rec.attributeName) < 0))) continue;
          mo._q.push(rec);
          if (!mo._t) mo._t = setTimeout((function (m) { return function () { deliver(m); }; })(mo), 0);
          break;
        }
      }
    };
    var rec = function (type, target, extra) {
      var r = { type: type, target: target, addedNodes: [], removedNodes: [], previousSibling: null,
                nextSibling: null, attributeName: null, attributeNamespace: null, oldValue: null };
      for (var k in extra) r[k] = extra[k];
      return r;
    };
    d.addEventListener('DOMNodeInserted', function (e) {
      var n = e.target, p = n.parentNode; if (!p || !observers.length) return;
      queue(rec('childList', p, { addedNodes: [n], previousSibling: n.previousSibling, nextSibling: n.nextSibling }), p);
    }, true);
    d.addEventListener('DOMNodeRemoved', function (e) {
      var n = e.target, p = n.parentNode; if (!p || !observers.length) return;
      queue(rec('childList', p, { removedNodes: [n], previousSibling: n.previousSibling, nextSibling: n.nextSibling }), p);
    }, true);
    d.addEventListener('DOMCharacterDataModified', function (e) {
      if (observers.length) queue(rec('characterData', e.target, { oldValue: e.prevValue }), e.target);
    }, true);
    if (EP) {
      var sa = EP.setAttribute, ra = EP.removeAttribute;
      EP.setAttribute = function (n, v) {
        var old = observers.length ? this.getAttribute(n) : null;
        sa.call(this, n, v);
        if (observers.length) queue(rec('attributes', this, { attributeName: String(n).toLowerCase(), oldValue: old }), this);
      };
      EP.removeAttribute = function (n) {
        var old = observers.length ? this.getAttribute(n) : null;
        ra.call(this, n);
        if (observers.length && old !== null) queue(rec('attributes', this, { attributeName: String(n).toLowerCase(), oldValue: old }), this);
      };
    }
    var MO = function MutationObserver(cb) { this._cb = cb; this._targets = []; this._q = []; this._t = 0; };
    MO.prototype.observe = function (node, opts) {
      opts = opts || {};
      if (opts.attributeFilter || opts.attributeOldValue) opts.attributes = true;
      if (opts.characterDataOldValue) opts.characterData = true;
      for (var i = 0; i < this._targets.length; i++) if (this._targets[i].node === node) { this._targets[i].opts = opts; return; }
      this._targets.push({ node: node, opts: opts });
      if (observers.indexOf(this) < 0) observers.push(this);
    };
    MO.prototype.disconnect = function () {
      this._targets = []; this._q = [];
      var i = observers.indexOf(this); if (i >= 0) observers.splice(i, 1);
    };
    MO.prototype.takeRecords = function () { var r = this._q; this._q = []; return r; };
    w.MutationObserver = MO;
  } else if (!w.MutationObserver) w.MutationObserver = w.WebKitMutationObserver;

  // crypto.randomUUID, only on top of a real CSPRNG
  if (w.crypto && w.crypto.getRandomValues && !w.crypto.randomUUID)
    w.crypto.randomUUID = function () {
      var b = new Uint8Array(16); w.crypto.getRandomValues(b);
      b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
      var h = []; for (var i = 0; i < 16; i++) h.push((b[i] + 256).toString(16).slice(1));
      return h.slice(0, 4).join('') + '-' + h.slice(4, 6).join('') + '-' + h.slice(6, 8).join('') + '-' + h.slice(8, 10).join('') + '-' + h.slice(10).join('');
    };

  // flex-wrap. The 2009 -webkit-box can't wrap, so a wrapping row of tiles becomes
  // one endless line and the browser zooms the whole page out to fit it. csslower
  // marks every rule that asks for wrapping with -webkit-box-lines:multiple, which
  // WebKit 534 cascades but never lays out, so the cascade has already decided which
  // elements wrap, even when display:flex and flex-wrap:wrap sit in separate utility
  // rules. Here, a horizontal box that carries the marker becomes a block whose
  // children float left: they fill a line and wrap, as flex-wrap would (no grow,
  // shrink or justify). Elements the page hides stay hidden: an element is only
  // marked while its own computed display is a box, and a resize starts over.
  if (d.addEventListener && w.getComputedStyle && d.getElementsByTagName) (function () {
    var CLS = '__eslw', re = /(^|\s)__eslw(\s|$)/, styled = 0, timer = 0;
    var style = function () {
      if (styled) return;
      var h = d.head || d.getElementsByTagName('head')[0];
      if (!h) return;
      var s = d.createElement('style');
      // three classes outrank the single-class utility that made it a box
      s.appendChild(d.createTextNode(
        '.__eslw.__eslw.__eslw{display:block!important}' +
        '.__eslw.__eslw.__eslwi{display:inline-block!important}' +
        '.__eslw.__eslw.__eslw>*{float:left}' +
        '.__eslw.__eslw.__eslw:after{content:"";display:table;clear:both}' +
        '.__eslw.__eslw.__eslw>.__eslwc{clear:left}' +
        '.__esls.__esls.__esls{-webkit-box-flex:0.0001!important}'));
      h.appendChild(s);
      styled = 1;
    };
    var scan = function () {
      timer = 0;
      if (!d.body) return;
      var all = d.body.getElementsByTagName('*'), hits = [];
      for (var i = 0; i < all.length; i++) {
        var el = all[i];
        if (re.test(el.className || '')) continue;
        var cs = w.getComputedStyle(el, null);
        if (!cs || cs.getPropertyValue('-webkit-box-lines') !== 'multiple') continue;
        var disp = cs.getPropertyValue('display');
        if (disp !== '-webkit-box' && disp !== '-webkit-inline-box') continue;
        if (cs.getPropertyValue('-webkit-box-orient') === 'vertical') continue;   // a column doesn't widen the page
        hits.push([el, disp === '-webkit-inline-box']);
      }
      if (hits.length) {
        style();
        for (var j = 0; j < hits.length; j++)
          hits[j][0].className += ' ' + CLS + (hits[j][1] ? ' __eslwi' : '');
      }
      shrink();
      var marked = d.getElementsByClassName ? d.getElementsByClassName(CLS) : [];
      for (var r = 0; r < marked.length; r++) rows(marked[r]);
    };
    // Floats alone snag: a short tile catches under a taller one on the line above,
    // leaving ragged columns. Break the lines the way flex-wrap does instead: fill a
    // line with the children's margin boxes, and the first child of each next line
    // gets clear:left, so a line starts below the tallest tile of the one before.
    var px = function (cs, n) { return parseFloat(cs.getPropertyValue(n)) || 0; };
    var rows = function (box) {
      var kids = [], k;
      for (k = box.firstChild; k; k = k.nextSibling)
        if (k.nodeType === 1) {
          if (/(^|\s)__eslwc(\s|$)/.test(k.className || '')) k.className = k.className.replace(/(^|\s)__eslwc(?=\s|$)/g, '');
          kids.push(k);
        }
      var bc = w.getComputedStyle(box, null);
      if (!bc) return;
      var avail = box.clientWidth - px(bc, 'padding-left') - px(bc, 'padding-right'), x = 0;
      for (var i = 0; i < kids.length; i++) {
        var kc = w.getComputedStyle(kids[i], null);
        if (!kc || kc.getPropertyValue('display') === 'none') continue;
        var pos = kc.getPropertyValue('position');
        if (pos === 'absolute' || pos === 'fixed') continue;
        var wd = kids[i].getBoundingClientRect().width + px(kc, 'margin-left') + px(kc, 'margin-right');
        if (x > 0 && x + wd > avail + 0.5) { kids[i].className += ' __eslwc'; x = 0; }
        x += wd;
      }
    };
    // flex-shrink. A modern flex item shrinks by default (flex-shrink:1); the 2009
    // box only shrinks children that are flexible (-webkit-box-flex > 0), so a row
    // holding a width:100% item next to others overflows (GitHub's header). For a
    // horizontal box whose in-flow children run past its right edge, and that isn't
    // a scroller (overflow other than visible: carousels overflow on purpose), its
    // widest rigid child gets a tiny flex, which lets the old box shrink it toward its
    // min-content width. A few rounds: a row may need more than one child to give way,
    // and inner rows change once their parent narrows.
    var shrink = function () {
      for (var round = 0; round < 3; round++) {
        var boxes = d.body.getElementsByTagName('*'), todo = [];
        for (var i = 0; i < boxes.length; i++) {
          var b = boxes[i], c = w.getComputedStyle(b, null);
          if (!c || c.getPropertyValue('display') !== '-webkit-box') continue;
          if (c.getPropertyValue('-webkit-box-orient') === 'vertical') continue;
          if (c.getPropertyValue('overflow-x') !== 'visible') continue;
          var right = b.getBoundingClientRect().right, widest = null, ww = 0, over = false;
          for (var k = b.firstChild; k; k = k.nextSibling) {
            if (k.nodeType !== 1) continue;
            var kc = w.getComputedStyle(k, null);
            if (!kc || kc.getPropertyValue('display') === 'none') continue;
            var pos = kc.getPropertyValue('position');
            if (pos === 'absolute' || pos === 'fixed') continue;
            var kr = k.getBoundingClientRect();
            if (kr.right > right + 1) over = true;
            if (parseFloat(kc.getPropertyValue('-webkit-box-flex')) === 0 && kr.width > ww
                && !/(^|\s)__esls(\s|$)/.test(k.className || '')) { widest = k; ww = kr.width; }
          }
          // only the widest: the old box would squeeze every flexible child, even
          // below its text (nav links overlapping); a modern row gives way mostly at
          // the big width:100% item, and the next round takes the next one if needed
          if (over && widest) todo.push(widest);
        }
        if (!todo.length) return;
        style();
        for (var t = 0; t < todo.length; t++) todo[t].className += ' __esls';
      }
    };
    var later = function (ms) { if (!timer) timer = setTimeout(scan, ms); };
    var reset = function () {
      var list = [];
      if (d.getElementsByClassName) {
        var m = d.getElementsByClassName(CLS), m2 = d.getElementsByClassName('__esls'),
            m3 = d.getElementsByClassName('__eslwc');
        for (var i = 0; i < m.length; i++) list.push(m[i]);
        for (i = 0; i < m2.length; i++) list.push(m2[i]);
        for (i = 0; i < m3.length; i++) list.push(m3[i]);
      }
      for (var k = 0; k < list.length; k++)
        list[k].className = list[k].className.replace(/(^|\s)__esl(wi?|wc|s)(?=\s|$)/g, '');
      later(200);
    };
    // content added later (React, lazy sections): rescan once the DOM settles. A
    // mutation listener slows every DOM change in this WebKit, so it only lives
    // until 15 s after load.
    var inserted = function () { later(500); };
    d.addEventListener('DOMNodeInserted', inserted, false);
    d.addEventListener('DOMContentLoaded', function () { scan(); }, false);
    w.addEventListener('load', function () {
      scan();
      setTimeout(function () { d.removeEventListener('DOMNodeInserted', inserted, false); later(0); }, 15000);
    }, false);
    w.addEventListener('resize', reset, false);
  })();

  // document.currentScript: the last script element in the document is the
  // running one for parser-inserted scripts, which is the common case.
  if (!('currentScript' in d)) {
    try {
      Object.defineProperty(d, 'currentScript', { configurable: true, get: function () {
        var s = d.getElementsByTagName('script');
        return s.length ? s[s.length - 1] : null;
      } });
    } catch (e) {}
  }
})(this);
