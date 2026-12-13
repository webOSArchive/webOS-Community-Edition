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
