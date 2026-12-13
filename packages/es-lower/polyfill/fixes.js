// eslower engine fixes for V8 2.5 (ES5). Runs after core-js, before dom.js.
(function (G) {
  var dp = Object.defineProperty, gopd = Object.getOwnPropertyDescriptor,
      gopn = Object.getOwnPropertyNames, hop = Object.prototype.hasOwnProperty;

  // ---- 1. defineProperty / freeze / seal / getOwnPropertyDescriptor -------------
  // V8 2.5's GetOwnProperty compares its internal descriptor array with `== false`.
  // That converts the array to a string, element by element, through a runtime
  // lookup of Array.prototype.toString; a property value with no toString
  // (Object.create(null), common in modern libraries) throws "Cannot convert object
  // to primitive value" out of defineProperty, freeze, seal and
  // getOwnPropertyDescriptor. An Array toString that tolerates such elements fixes
  // every caller at once, including core-js's internally captured ones.
  var isConvErr = function (e) {
    return e instanceof TypeError && /convert object to primitive/.test(e.message);
  };
  try { Object.freeze({ a: Object.create(null) }); } catch (probe) {
    if (isConvErr(probe)) {
      var nativeArrayToString = Array.prototype.toString;
      dp(Array.prototype, 'toString', { writable: true, configurable: true, enumerable: false,
        value: function toString() {
          try { return nativeArrayToString.call(this); } catch (e) {
            if (!isConvErr(e)) throw e;
            var out = [];
            for (var i = 0; i < this.length; i++) {
              var v = this[i];
              if (v == null) { out.push(''); continue; }
              try { out.push(String(v)); } catch (e2) { out.push('[object Object]'); }
            }
            return out.join(',');
          }
        } });
    }
  }

  // ---- 1b. Symbol.prototype[@@toPrimitive] --------------------------------------
  // Without native symbols core-js's Symbol values are objects, and its
  // @@toPrimitive returns that object. Babel's _toPrimitive helper (in many shipped
  // bundles: axios, …) then throws "@@toPrimitive must return a primitive value" on
  // a [Symbol.iterator]() class member. Return the string key core-js already uses
  // for symbol-keyed properties, so the helper and core-js agree on the key.
  var S = G.Symbol;
  if (typeof S === 'function' && typeof S('x') === 'object' && S.toPrimitive) {
    try {
      dp(S.prototype, S.toPrimitive, { configurable: true, writable: true, enumerable: false,
        value: function () { return S.prototype.toString.call(this); } });
    } catch (e) {}
  }

  // ---- 2. RegExp `u` flag -------------------------------------------------------
  // SWC turns /…/u into RegExp("…", "u") with \p{…} already expanded to code-point
  // ranges. V8 2.5 has no `u`: rewrite \u{…} escapes and astral characters/ranges
  // as UTF-16 surrogate sequences, then drop the flag. Approximations: `.` and
  // negated classes still see an astral character as two units.
  var NativeRegExp = G.RegExp;
  // Probe behaviour, not acceptance: core-js's RegExp accepts and ignores u and s.
  var uSupported = false, sSupported = false;
  try { uSupported = new NativeRegExp('\\u{61}', 'u').test('a'); } catch (e) {}
  try { sSupported = new NativeRegExp('a.b', 's').test('a\nb'); } catch (e) {}
  if (!uSupported || !sSupported) {
    var hex4 = function (n) { var s = n.toString(16).toUpperCase(); while (s.length < 4) s = '0' + s; return '\\u' + s; };
    var pair = function (cp) {
      cp -= 0x10000;
      return [0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF)];
    };
    var astralRange = function (a, b) {          // a..b, both >= 0x10000 -> alternation
      var A = pair(a), B = pair(b), out = [];
      if (A[0] === B[0]) return [hex4(A[0]) + '[' + hex4(A[1]) + '-' + hex4(B[1]) + ']'];
      out.push(hex4(A[0]) + '[' + hex4(A[1]) + '-\\uDFFF]');
      if (A[0] + 1 <= B[0] - 1) out.push('[' + hex4(A[0] + 1) + '-' + hex4(B[0] - 1) + '][\\uDC00-\\uDFFF]');
      out.push(hex4(B[0]) + '[\\uDC00-' + hex4(B[1]) + ']');
      return out;
    };
    // Read one atom at src[i]: returns {cp, raw, len}. cp is set for single characters.
    var readAtom = function (src, i) {
      var c = src.charAt(i);
      if (c === '\\') {
        var n = src.charAt(i + 1);
        if (n === 'u' && src.charAt(i + 2) === '{') {
          var j = src.indexOf('}', i + 3);
          return { cp: parseInt(src.slice(i + 3, j), 16), len: j + 1 - i };
        }
        if (n === 'u' && /^[0-9A-Fa-f]{4}$/.test(src.substr(i + 2, 4))) {
          var hi = parseInt(src.substr(i + 2, 4), 16);
          if (hi >= 0xD800 && hi <= 0xDBFF && src.substr(i + 6, 2) === '\\u' &&
              /^[Dd][C-Fc-f][0-9A-Fa-f]{2}$/.test(src.substr(i + 8, 4))) {
            var lo = parseInt(src.substr(i + 8, 4), 16);
            return { cp: (hi - 0xD800) * 0x400 + (lo - 0xDC00) + 0x10000, len: 12 };
          }
          return { cp: hi, len: 6 };
        }
        if (n === 'x' && /^[0-9A-Fa-f]{2}$/.test(src.substr(i + 2, 2)))
          return { cp: parseInt(src.substr(i + 2, 2), 16), len: 4 };
        if (/[dDwWsSbB]/.test(n)) return { raw: c + n, len: 2 };
        var esc = { n: 10, r: 13, t: 9, v: 11, f: 12, '0': 0 };
        if (hop.call(esc, n)) return { cp: esc[n], len: 2 };
        return { cp: n.charCodeAt(0), len: 2 };
      }
      var code = src.charCodeAt(i);
      if (code >= 0xD800 && code <= 0xDBFF) {
        var low = src.charCodeAt(i + 1);
        if (low >= 0xDC00 && low <= 0xDFFF)
          return { cp: (code - 0xD800) * 0x400 + (low - 0xDC00) + 0x10000, len: 2 };
      }
      return { cp: code, len: 1 };
    };
    var bmpChar = function (cp) {
      return (cp < 0x20 || cp > 0x7E || /[\\\]\[\-^]/.test(String.fromCharCode(cp))) ? hex4(cp) : String.fromCharCode(cp);
    };
    var translateClass = function (src, i) {     // src[i] === '['; returns {out, end}
      var neg = src.charAt(i + 1) === '^', k = i + (neg ? 2 : 1), bmpA = [], astral = [];
      while (k < src.length && src.charAt(k) !== ']') {
        var a = readAtom(src, k); k += a.len;
        if (a.raw) { bmpA.push(a.raw); continue; }
        var lo = a.cp, hi = a.cp;
        if (src.charAt(k) === '-' && src.charAt(k + 1) !== ']') {
          var b = readAtom(src, k + 1);
          if (!b.raw) { hi = b.cp; k += 1 + b.len; }
        }
        if (lo <= 0xFFFF) bmpA.push(bmpChar(lo) + (hi > lo ? '-' + bmpChar(Math.min(hi, 0xFFFF)) : ''));
        if (hi >= 0x10000) astral.push.apply(astral, astralRange(Math.max(lo, 0x10000), hi));
      }
      var bmp = bmpA.join(''), cls = '[' + (neg ? '^' : '') + bmp + ']';
      if (neg && astral.length)                  // not any listed astral char, then one char
        return { out: '(?:(?!' + astral.join('|') + ')(?:[\\uD800-\\uDBFF][\\uDC00-\\uDFFF]|' +
                      '[^' + bmp + '\\uD800-\\uDFFF]))', end: k + 1 };
      if (!astral.length) return { out: cls === '[]' ? '(?!)' : cls, end: k + 1 };
      return { out: '(?:' + (bmp ? cls + '|' : '') + astral.join('|') + ')', end: k + 1 };
    };
    var translateU = function (src) {
      var out = [], i = 0;
      while (i < src.length) {
        var c = src.charAt(i);
        if (c === '[') { var t = translateClass(src, i); out.push(t.out); i = t.end; continue; }
        if (c === '\\' && /[dDwWsSbB1-9kpP]/.test(src.charAt(i + 1))) { out.push(src.substr(i, 2)); i += 2; continue; }
        if (c === '\\' || src.charCodeAt(i) >= 0xD800) {
          var a = readAtom(src, i);
          if (a.cp !== undefined && a.cp > 0xFFFF) {
            var p = pair(a.cp); out.push('(?:' + hex4(p[0]) + hex4(p[1]) + ')');
            i += a.len; continue;
          }
          if (a.cp !== undefined && src.charAt(i + 1) === 'u' && src.charAt(i + 2) === '{') {
            out.push(hex4(a.cp)); i += a.len; continue;
          }
          out.push(src.substr(i, a.len)); i += a.len; continue;
        }
        out.push(c); i++;
      }
      return out.join('');
    };
    var dotAll = function (src) {                // `.` outside classes and escapes -> [\s\S]
      var out = '', inCls = false;
      for (var i = 0; i < src.length; i++) {
        var c = src.charAt(i);
        if (c === '\\') { out += c + src.charAt(i + 1); i++; continue; }
        if (c === '[') inCls = true; else if (c === ']') inCls = false;
        out += (c === '.' && !inCls) ? '[\\s\\S]' : c;
      }
      return out;
    };
    var memo = {};
    var RegExpU = function RegExp(pattern, flags) {
      var isRe = pattern instanceof NativeRegExp;
      if (!(this instanceof RegExpU) && isRe && flags === undefined) return pattern;
      var src = isRe ? pattern.source : (pattern === undefined ? '' : String(pattern));
      var f = flags === undefined ? (isRe ? (pattern.global ? 'g' : '') + (pattern.ignoreCase ? 'i' : '') + (pattern.multiline ? 'm' : '') : '') : String(flags);
      if ((!uSupported && f.indexOf('u') >= 0) || (!sSupported && f.indexOf('s') >= 0)) {
        var key = f + '/' + src;                 // libraries rebuild the same big patterns
        if (hop.call(memo, key)) { src = memo[key].src; f = memo[key].f; }
        else {
          var f0 = f;
          if (!uSupported && f.indexOf('u') >= 0) { src = translateU(src); f = f.replace('u', ''); }
          if (!sSupported && f.indexOf('s') >= 0) { src = dotAll(src); f = f.replace('s', ''); }
          memo[f0 + '/' + (isRe ? pattern.source : String(pattern))] = { src: src, f: f };
        }
      }
      return new NativeRegExp(src, f);
    };
    RegExpU.prototype = NativeRegExp.prototype;
    try { dp(NativeRegExp.prototype, 'constructor', { value: RegExpU, writable: true, configurable: true }); } catch (e) {}
    var statics = ['$1', '$2', '$3', '$4', '$5', '$6', '$7', '$8', '$9', 'lastMatch', 'input', '$_'];
    for (var s = 0; s < statics.length; s++) (function (name) {
      try { dp(RegExpU, name, { get: function () { return NativeRegExp[name]; } }); } catch (e) {}
    })(statics[s]);
    G.RegExp = RegExpU;
    G.__eslTranslateU = translateU;              // for tests
  }
})(this);

// 3. Function name/length are read-only in V8 2.5 (ES2015 made them configurable).
// Bundlers rename functions with Object.defineProperty(fn, "name", {value: ...})
// (Turbopack's chunk loader, esbuild's keepNames __name helper); on V8 2.5 that
// throws and takes the whole module down (BBC, The Verge). The name is cosmetic:
// leave it as it was and carry on.
(function () {
  var dp = Object.defineProperty;
  var probe = function () {};
  try { dp(probe, 'name', { value: 'x', configurable: true }); return; } catch (e) {}
  var wrapped = function defineProperty(o, k, d) {
    try { return dp(o, k, d); } catch (e) {
      if (typeof o === 'function' && (k === 'name' || k === 'length')) return o;
      throw e;
    }
  };
  dp(Object, 'defineProperty', { value: wrapped, writable: true, configurable: true });
  if (typeof Reflect === 'object' && Reflect.defineProperty) {
    var rdp = Reflect.defineProperty;
    dp(Reflect, 'defineProperty', { value: function defineProperty(o, k, d) {
      return typeof o === 'function' && (k === 'name' || k === 'length') ? (function () { try { return rdp(o, k, d); } catch (e) { return false; } })() : rdp(o, k, d);
    }, writable: true, configurable: true });
  }
})();

// 4. A global Iterator whose prototype is the one array, Map and Set iterators share.
// The lowered generator helper (_ts_generator) builds generator objects on
// Iterator.prototype when Iterator exists, and on Object.prototype otherwise. Pages
// that "polyfill" iterator helpers by assigning to each iterator's prototype
// (Facebook adds drop, map, filter, ... to every type it finds) then put enumerable
// methods on Object.prototype, and every for-in loop on the page sees them
// (Facebook's two-step verification page rendered blank).
(function (G) {
  if (typeof G.Iterator === 'function') return;
  var ip;
  try { ip = Object.getPrototypeOf(Object.getPrototypeOf([].keys())); } catch (e) { return; }
  if (!ip || ip === Object.prototype) return;
  var Iterator = function Iterator() {};
  Iterator.prototype = ip;
  try {
    Object.defineProperty(ip, 'constructor', { value: Iterator, writable: true, configurable: true, enumerable: false });
    Object.defineProperty(G, 'Iterator', { value: Iterator, writable: true, configurable: true, enumerable: false });
  } catch (e) { G.Iterator = Iterator; }
})(this);
