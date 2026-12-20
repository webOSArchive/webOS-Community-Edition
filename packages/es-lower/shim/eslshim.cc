// eslshim: LD_PRELOADed into BrowserServer only. Interposes v8::Script::Compile
// (the 4-argument overload; the 3-argument one reaches it through the PLT).
//
// Fast path: compile as-is. Only when V8 2.5 throws a SyntaxError is the source
// lowered to ES5 by the eslower helper and compiled again. Lowered results are
// cached by SHA-256 of the source; sources eslower can't lower are remembered too.
// Once per page context the polyfill bundle runs before the page's first script.
//
// Everything but this .so lives in cryptofs, unpacked there from a seed on the
// rootfs by the ce-eslower-seed job (see packages/es-lower/README.md):
//   ESL_HOME     /media/cryptofs/eslower: eslower, csslower, polyfill.js
//                cache/   lowered scripts and sheets (owned by luna, uid 1000)
//                eslower.log   what was lowered or failed (small, rotated)
//                off      present: pass everything through
//                cssoff   present: pass stylesheets through
//                debug    present when BrowserServer starts: log uncaught page
//                         errors with stack traces too
// A missing helper (cryptofs not mounted yet, USB drive mode, package removed)
// means pass-through, never a remembered failure.

#include <v8.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <dirent.h>
#include <sys/mman.h>
#include <string>
#include <vector>
#include <map>

#include "sha256.h"

using namespace v8;

typedef Local<Script> (*CompileFn)(Handle<String>, ScriptOrigin*, ScriptData*, Handle<String>);

static CompileFn real_compile;
static int depth;                 // reentrancy: our own compiles go straight through
static const char* bin_path;
static const char* poly_path;
static const char* cache_dir;
static const char* log_path;
static std::string poly_src;
static bool poly_loaded;
static const size_t MAX_SRC = 8 * 1024 * 1024;
static const long CACHE_CAP = 48L * 1024 * 1024;
static const int JS_TIMEOUT_MS = 30000;      // ~6 MB of script; the page waits meanwhile
static const int CSS_TIMEOUT_MS = 5000;      // GitHub's largest sheet (836 KB) takes 0.8 s
static const char* home_dir;
static bool debug_on;

static const char* envor(const char* k, const char* d) {
    const char* v = getenv(k);
    return v ? v : d;
}

// 64-bit on purpose: long is 32 bits on the TouchPad, and seconds * 1000 in a long
// wraps every 49.7 days and is negative half of that time. It broke the polyfill
// retry below from 2026-12-16 (no page got polyfill.js until the sign flipped back).
static long long now_ms() {
    struct timeval tv;
    gettimeofday(&tv, 0);
    return (long long)tv.tv_sec * 1000LL + tv.tv_usec / 1000;
}

static void logf(const char* fmt, ...) {
    if (!log_path || !*log_path) return;
    struct stat st;
    if (stat(log_path, &st) == 0 && st.st_size > 128 * 1024) {   // keep the newest half-ish
        std::string old = std::string(log_path) + ".1";
        rename(log_path, old.c_str());
    }
    FILE* f = fopen(log_path, "a");
    if (!f) return;
    time_t t = time(0);
    struct tm tm;
    localtime_r(&t, &tm);
    fprintf(f, "%02d:%02d:%02d ", tm.tm_hour, tm.tm_min, tm.tm_sec);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fputc('\n', f);
    fclose(f);
}

static bool exists(const std::string& p) {
    struct stat st;
    return stat(p.c_str(), &st) == 0;
}

// Uncaught exceptions (anywhere in the page) go to the log: how a site fails.
static void on_message(Handle<Message> m, Handle<Value>) {
    String::Utf8Value msg(m->Get());
    std::string res = "?";
    Handle<Value> rn = m->GetScriptResourceName();
    if (!rn.IsEmpty() && rn->IsString()) {
        String::Utf8Value r(rn);
        if (*r) res.assign(*r, r.length());
    }
    // Up to 6 frames, so a throw inside a one-line minified file is still placeable.
    std::string st;
    Handle<StackTrace> tr = m->GetStackTrace();
    if (!tr.IsEmpty()) {
        int n = tr->GetFrameCount();
        for (int i = 0; i < n && i < 6; i++) {
            Local<StackFrame> f = tr->GetFrame(i);
            String::Utf8Value fn(f->GetFunctionName()), sn(f->GetScriptName());
            char buf[600];
            snprintf(buf, sizeof buf, " | %.40s@%.200s:%d:%d", *fn && fn.length() ? *fn : "<anon>",
                     *sn ? *sn : "?", f->GetLineNumber(), f->GetColumn());
            st += buf;
        }
    }
    logf("uncaught %s:%d %s%s", res.c_str(), m->GetLineNumber(), *msg ? *msg : "?", st.c_str());
}

// /var/cache/eslower/off present: pass everything through untouched (A/B and kill switch).
// The browser's Preferences > "Modern Polyfills" toggle: system preference
// ceModernPolyfills (systemservice keeps them in this world-readable sqlite file).
// Absent = on. Read through the device's own libsqlite3, again only when the file
// changes; a busy or unreadable database keeps the last answer.
static const char* PREFS_DB = "/var/luna/preferences/systemprefs.db";
typedef int (*SqlOpenFn)(const char*, void**, int, const char*);
typedef int (*SqlPrepFn)(void*, const char*, int, void**, const char**);
typedef int (*SqlStepFn)(void*);
typedef const unsigned char* (*SqlTextFn)(void*, int);
typedef int (*SqlFinFn)(void*);
typedef int (*SqlCloseFn)(void*);

static bool pref_disabled() {
    static bool loaded, disabled;
    static time_t mt; static off_t sz;
    static SqlOpenFn s_open; static SqlPrepFn s_prep; static SqlStepFn s_step;
    static SqlTextFn s_text; static SqlFinFn s_fin; static SqlCloseFn s_close;
    struct stat st;
    if (stat(PREFS_DB, &st) != 0) return disabled;
    if (loaded && st.st_mtime == mt && st.st_size == sz) return disabled;
    if (!s_open) {
        void* h = dlopen("libsqlite3.so.0", RTLD_NOW | RTLD_LOCAL);
        if (!h) return disabled;
        s_open = (SqlOpenFn)dlsym(h, "sqlite3_open_v2");
        s_prep = (SqlPrepFn)dlsym(h, "sqlite3_prepare_v2");
        s_step = (SqlStepFn)dlsym(h, "sqlite3_step");
        s_text = (SqlTextFn)dlsym(h, "sqlite3_column_text");
        s_fin = (SqlFinFn)dlsym(h, "sqlite3_finalize");
        s_close = (SqlCloseFn)dlsym(h, "sqlite3_close");
        if (!s_open || !s_prep || !s_step || !s_text || !s_fin || !s_close) { s_open = 0; return disabled; }
    }
    void* db = 0;
    if (s_open(PREFS_DB, &db, 1 /* SQLITE_OPEN_READONLY */, 0) == 0 && db) {
        void* stmt = 0;
        if (s_prep(db, "SELECT value FROM Preferences WHERE key='ceModernPolyfills'", -1, &stmt, 0) == 0 && stmt) {
            int rc = s_step(stmt);
            if (rc == 100 /* SQLITE_ROW */) {
                const unsigned char* v = s_text(stmt, 0);
                disabled = v && strstr((const char*)v, "false");
                loaded = true; mt = st.st_mtime; sz = st.st_size;
            } else if (rc == 101 /* SQLITE_DONE: no such key */) {
                disabled = false;
                loaded = true; mt = st.st_mtime; sz = st.st_size;
            }
            s_fin(stmt);
        }
        s_close(db);
    }
    return disabled;
}

static bool switched_off() {
    return exists(std::string(home_dir) + "/off") || pref_disabled();
}

static const char* css_bin_path;

static void cfg_init() {
    if (cache_dir) return;
    home_dir = envor("ESL_HOME", "/media/cryptofs/eslower");
    static std::string h(home_dir), b = h + "/eslower", c = h + "/csslower", p = h + "/polyfill.js",
                       cd = h + "/cache", lg = h + "/eslower.log";
    bin_path = b.c_str();
    css_bin_path = c.c_str();
    poly_path = p.c_str();
    cache_dir = cd.c_str();
    log_path = lg.c_str();
    mkdir(cache_dir, 0755);
    debug_on = exists(h + "/debug");
}

static void init() {
    if (real_compile) return;
    cfg_init();
    real_compile = (CompileFn)dlsym(RTLD_NEXT,
        "_ZN2v86Script7CompileENS_6HandleINS_6StringEEEPNS_12ScriptOriginEPNS_10ScriptDataES3_");
    if (debug_on) {
        V8::AddMessageListener(on_message);
        V8::SetCaptureStackTraceForUncaughtExceptions(true, 6);
    }
    logf("eslshim loaded in pid %d", (int)getpid());
}

static bool read_file(const std::string& p, std::string& out) {
    int fd = open(p.c_str(), O_RDONLY);
    if (fd < 0) return false;
    out.clear();
    char buf[65536];
    ssize_t n;
    while ((n = read(fd, buf, sizeof buf)) > 0) out.append(buf, n);
    close(fd);
    return n == 0;
}

static bool write_file(const std::string& p, const char* d, size_t n) {
    int fd = open(p.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return false;
    while (n) {
        ssize_t w = write(fd, d, n);
        if (w <= 0) { close(fd); unlink(p.c_str()); return false; }
        d += w; n -= w;
    }
    close(fd);
    return true;
}

// Keep the cache under CACHE_CAP: drop the least recently modified entries.
struct ent { std::string p; time_t m; long s; };

static void trim_cache() {
    DIR* d = opendir(cache_dir);
    if (!d) return;
    std::vector<ent> v;
    long total = 0;
    struct dirent* e;
    while ((e = readdir(d))) {
        if (e->d_name[0] == '.' || !strcmp(e->d_name, "eslower.log")) continue;
        ent x;
        x.p = std::string(cache_dir) + "/" + e->d_name;
        struct stat st;
        if (stat(x.p.c_str(), &st) != 0) continue;
        x.m = st.st_mtime; x.s = st.st_size;
        total += x.s;
        v.push_back(x);
    }
    closedir(d);
    while (total > CACHE_CAP && !v.empty()) {
        size_t o = 0;
        for (size_t i = 1; i < v.size(); i++) if (v[i].m < v[o].m) o = i;
        unlink(v[o].p.c_str());
        total -= v[o].s;
        v.erase(v.begin() + o);
    }
}

// Run helper `bin` over src, through the cache (<sha256><ext>). Returns true with out
// filled, false if it can't be lowered (remembered in <sha256><ext>.bad).
static bool lower_with(const char* bin, const char* ext, const std::string& src,
                       const std::string& name, std::string& out, int timeout_ms) {
    if (access(bin, X_OK) != 0) return false;   // not unpacked / not mounted: no verdict
    // the helper's size and mtime are part of the key: a new helper, fresh results
    char hex[65];
    struct stat bs;
    std::string keyed = src;
    if (stat(bin, &bs) == 0) {
        char salt[64];
        snprintf(salt, sizeof salt, "\n/*%ld.%ld*/", (long)bs.st_size, (long)bs.st_mtime);
        keyed += salt;
    }
    sha256_hex((const unsigned char*)keyed.data(), keyed.size(), hex);
    std::string base = std::string(cache_dir) + "/" + hex;
    std::string js = base + ext, bad = js + ".bad";
    if (read_file(js, out)) {
        utimes(js.c_str(), 0);          // recently used: trim keeps it
        logf("cache %s %lu", name.c_str(), (unsigned long)src.size());
        return true;
    }
    if (exists(bad)) {
        logf("known-bad %s", name.c_str());
        return false;
    }
    std::string in = base + ".in", tmp = base + ".tmp", err = base + ".err";
    if (!write_file(in, src.data(), src.size())) return false;
    long long t0 = now_ms();
    pid_t pid = fork();
    if (pid == 0) {
        int i = open(in.c_str(), O_RDONLY);
        int o = open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
        // stderr kept: on failure its first line goes in the log
        int e = open(err.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (i < 0 || o < 0) _exit(127);
        dup2(i, 0); dup2(o, 1);
        if (e >= 0) dup2(e, 2);
        for (int fd = 3; fd < 1024; fd++) close(fd);
        execl(bin, bin, (char*)0);
        _exit(127);
    }
    bool ok = false;
    int status = 0;
    if (pid > 0) {
        for (;;) {
            pid_t r = waitpid(pid, &status, WNOHANG);
            if (r == pid) { ok = WIFEXITED(status) && WEXITSTATUS(status) == 0; break; }
            if (r < 0 && errno == ECHILD) {     // SIGCHLD ignored: no status to read
                ok = false; break;
            }
            if (now_ms() - t0 > timeout_ms) {
                kill(pid, SIGKILL);
                waitpid(pid, &status, 0);
                logf("timeout %s", name.c_str());
                break;
            }
            usleep(5000);
        }
    }
    // the helper's reason, one line, for the log
    std::string why;
    if (!ok) {
        std::string e;
        if (read_file(err, e)) {
            size_t nl = e.find('\n');
            why = e.substr(0, std::min(nl, (size_t)240));
        }
        if (pid > 0 && WIFSIGNALED(status)) {
            char sig[32];
            snprintf(sig, sizeof sig, "signal %d%s", WTERMSIG(status), why.empty() ? "" : ": ");
            why = sig + why;
        }
    }
    unlink(err.c_str());
    // debug: keep the failing input for a repro on the PC
    if (!ok && debug_on && pid > 0) rename(in.c_str(), (base + ".failed" + ext).c_str());
    else unlink(in.c_str());
    if (ok && read_file(tmp, out) && !out.empty()) {
        rename(tmp.c_str(), js.c_str());
        logf("lowered %s %lu->%lu %ldms", name.c_str(), (unsigned long)src.size(),
             (unsigned long)out.size(), (long)(now_ms() - t0));
        trim_cache();
        return true;
    }
    unlink(tmp.c_str());
    if (pid <= 0 || (WIFEXITED(status) && WEXITSTATUS(status) == 127)) {   // couldn't run it
        logf("helper-unavailable %s", name.c_str());
        return false;
    }
    write_file(bad, "", 0);
    logf("lower-failed %s %ldms%s%s", name.c_str(), (long)(now_ms() - t0),
         why.empty() ? "" : " ", why.c_str());
    return false;
}

static bool lower(const std::string& src, const std::string& name, std::string& out) {
    return lower_with(bin_path, ".js", src, name, out, JS_TIMEOUT_MS);
}

static std::string origin_name(ScriptOrigin* origin) {
    if (!origin) return "(no origin)";
    Handle<Value> n = origin->ResourceName();
    if (n.IsEmpty() || !n->IsString()) return "(inline)";
    String::Utf8Value u(n);
    return *u ? std::string(*u, u.length()) : "(?)";
}

// Once per context, before the page's first script: run the polyfills.
static void ensure_polyfills() {
    if (!Context::InContext()) return;
    Local<Object> g = Context::GetCurrent()->Global();
    Local<String> flag = String::New("__eslPoly");
    if (g->Has(flag)) return;
    static long long poly_tried;      // 0: never tried, so the first context always reads
    if (!poly_loaded && (!poly_tried || now_ms() - poly_tried > 10000)) {   // cryptofs may not be up yet
        poly_tried = now_ms();
        if (read_file(poly_path, poly_src) && !poly_src.empty()) poly_loaded = true;
        else poly_src.clear();
    }
    if (poly_src.empty()) return;          // try again in a later context
    g->Set(flag, True(), DontEnum);
    TryCatch tc;
    ScriptOrigin o(String::New("eslower:polyfill.js"));
    Local<Script> s = real_compile(String::New(poly_src.data(), poly_src.size()), &o, 0, Handle<String>());
    if (!s.IsEmpty()) s->Run();
    if (tc.HasCaught()) {
        String::Utf8Value m(tc.Exception());
        logf("polyfill threw: %s", *m ? *m : "?");
    }
}

// CSS variables set at run time (layer 3): csslower appends a JSON table of the
// declarations it couldn't resolve. Stylesheets of the CDN origin are closed to page
// script (cssRules is null cross-origin), so the table travels here instead: queued
// as sheets are parsed, and pushed into window.__eslRTq by a small script run just
// before the next script the page compiles (dom.js inserts `<script>;</script>`
// when it wants the queue flushed). dom.js resolves and applies it.
static std::vector<std::string> rt_pending;
static size_t rt_pending_bytes;
static const size_t RT_PENDING_MAX = 4 << 20;

static void rt_queue(const std::string& json) {
    while (!rt_pending.empty() && rt_pending_bytes + json.size() > RT_PENDING_MAX) {
        rt_pending_bytes -= rt_pending.front().size();
        rt_pending.erase(rt_pending.begin());
    }
    rt_pending.push_back(json);
    rt_pending_bytes += json.size();
}

static void deliver_rt() {
    if (rt_pending.empty() || !Context::InContext()) return;
    std::string js = "(function(q){";
    for (size_t i = 0; i < rt_pending.size(); i++) { js += "q.push("; js += rt_pending[i]; js += ");"; }
    js += "if(window.__eslRTgo)window.__eslRTgo();})(window.__eslRTq||(window.__eslRTq=[]));";
    rt_pending.clear();
    rt_pending_bytes = 0;
    TryCatch tc;
    ScriptOrigin o(String::New("eslower:vars.js"));
    Local<Script> sc = real_compile(String::New(js.data(), js.size()), &o, 0, Handle<String>());
    if (!sc.IsEmpty()) sc->Run();
    if (tc.HasCaught()) {
        String::Utf8Value m(tc.Exception());
        logf("vars table threw: %s", *m ? *m : "?");
    }
}

namespace v8 {

Local<Script> Script::Compile(Handle<String> source, ScriptOrigin* origin,
                              ScriptData* pre_data, Handle<String> script_data) {
    init();
    if (!real_compile) return Local<Script>();
    if (depth || switched_off()) return real_compile(source, origin, pre_data, script_data);
    depth++;
    ensure_polyfills();
    deliver_rt();
    Local<Script> r;
    {
        TryCatch tc;
        r = real_compile(source, origin, pre_data, script_data);
        if (r.IsEmpty() && tc.HasCaught()) {
            String::Utf8Value ex(tc.Exception());
            bool syntax = *ex && strncmp(*ex, "SyntaxError", 11) == 0;
            std::string out;
            if (syntax && source->Utf8Length() <= (int)MAX_SRC) {
                String::Utf8Value su(source);
                std::string src(*su ? *su : "", su.length());
                std::string name = origin_name(origin);
                if (lower(src, name, out)) {
                    TryCatch tc2;
                    Local<Script> r2 = real_compile(String::New(out.data(), out.size()),
                                                    origin, 0, script_data);
                    if (!r2.IsEmpty()) {
                        depth--;
                        return r2;                      // tc swallows the first error
                    }
                    String::Utf8Value ex2(tc2.Exception());
                    logf("still-fails %s: %s", name.c_str(), *ex2 ? *ex2 : "?");
                }
            }
            tc.ReThrow();                               // the caller sees the original error
        }
    }
    depth--;
    return r;
}

}  // namespace v8

// ---------------------------------------------------------------------------------
// CSS: every stylesheet (<link>, <style>, @import) reaches
// WebCore::CSSParser::parseSheet(CSSStyleSheet*, const String&, int, RuleRangeMap*).
// It isn't exported, so the shim patches its entry at load time (ARM: two words,
// "ldr pc,[pc,#-4]; .word hook") after checking the bytes are the ones it expects.
// The text goes through csslower (cached like scripts), and the parser gets a new
// String built with WTF::String::fromUTF8. Offsets are for the CE libWebKitLuna
// (md5 9c3a2e3e...); any other build fails the byte check and is left alone.

struct WTFStringImpl { unsigned refAndFlags; unsigned length; const unsigned short* data; };
struct WTFString { WTFStringImpl* impl; };
typedef void (*ParseSheetFn)(void* parser, void* sheet, const WTFString* str, int line, void* map);
typedef void (*FromUTF8Fn)(WTFString* ret, const char* s, size_t n);
typedef void (*ImplDtorFn)(WTFStringImpl*);
typedef void (*BaseURLFn)(void* ret, void* styleBase);   // KURL StyleBase::baseURL() const
typedef void (*KURLDtorFn)(void* kurl);

static const unsigned OFF_PARSESHEET = 0x158e68, OFF_FROMUTF8 = 0x3b9f04, OFF_IMPLDTOR = 0x3f8b9c,
                      OFF_BASEURL = 0x1b0280, OFF_KURLDTOR = 0x0e8474;
static BaseURLFn wtf_base_url;
static KURLDtorFn wtf_kurl_dtor;
static ParseSheetFn orig_parse_sheet;
static FromUTF8Fn wtf_from_utf8;
static ImplDtorFn wtf_impl_dtor;
static int css_depth;

static void utf16_to_utf8(const unsigned short* d, unsigned n, std::string& o) {
    o.clear(); o.reserve(n + n / 8);
    for (unsigned i = 0; i < n; i++) {
        unsigned c = d[i];
        if (c >= 0xd800 && c < 0xdc00 && i + 1 < n && d[i + 1] >= 0xdc00 && d[i + 1] < 0xe000)
            c = 0x10000 + ((c - 0xd800) << 10) + (d[++i] - 0xdc00);
        if (c < 0x80) o += (char)c;
        else if (c < 0x800) { o += (char)(0xc0 | c >> 6); o += (char)(0x80 | (c & 63)); }
        else if (c < 0x10000) { o += (char)(0xe0 | c >> 12); o += (char)(0x80 | (c >> 6 & 63)); o += (char)(0x80 | (c & 63)); }
        else { o += (char)(0xf0 | c >> 18); o += (char)(0x80 | (c >> 12 & 63)); o += (char)(0x80 | (c >> 6 & 63)); o += (char)(0x80 | (c & 63)); }
    }
}

static void wtf_deref(WTFStringImpl* impl) {
    if (!impl) return;
    impl->refAndFlags -= 0x80;
    if (!(impl->refAndFlags & ~0x3fu)) { wtf_impl_dtor(impl); free(impl); }
}

// scheme://host of the sheet's base URL ("" if unknown)
static std::string sheet_origin(void* sheet) {
    if (!wtf_base_url || !sheet) return "";
    unsigned buf[64];                        // KURL is ~0x40 bytes here; String m_string first
    memset(buf, 0, sizeof buf);
    wtf_base_url(buf, sheet);
    std::string u;
    WTFStringImpl* impl = (WTFStringImpl*)buf[0];
    if (impl && impl->length < 4096) utf16_to_utf8(impl->data, impl->length, u);
    wtf_kurl_dtor(buf);
    size_t p = u.find("://");
    if (p == std::string::npos) return u.substr(0, u.find(':'));
    size_t e = u.find('/', p + 3);
    return u.substr(0, e);
}

// Global custom properties (:root etc.) a site's sheets defined, handed to its later
// sheets: var() in one file often refers to another. Kept per origin, in memory.
// Global custom properties (:root etc.) each origin's sheets defined: var() in one
// file often refers to another. Per origin, in memory, name -> "--name:value".
// A sheet gets only the ones it uses (and those they use), sorted, so its input,
// and with it its cache entry, stays the same from visit to visit.
struct CssCtx { std::map<std::string, std::string> vars; };
static std::vector<std::pair<std::string, CssCtx> > css_ctx;
static const char* CSS_SRC_MARK = "\n/*@@eslsrc@@*/\n";
static const char* CSS_VARS_MARK = "\n/*@@eslvars@@*/\n";
static const char* CSS_RT_MARK = "\n/*@@eslrt@@*/\n";

static int ctx_add(CssCtx& cx, const std::string& t);

// The map is also kept on disk (cache/vars-<origin hash>.css), because sheets parse
// in the order they arrive: a sheet that uses a theme's variables before the sheet
// defining them has come in lost those declarations (GitHub's header turned dark on
// some loads and not others). From the second visit on, every sheet sees them all.
static std::string ctx_file(const std::string& origin) {
    char hex[65];
    sha256_hex((const unsigned char*)origin.data(), origin.size(), hex);
    return std::string(cache_dir) + "/vars-" + std::string(hex, 16) + ".css";
}

static void ctx_save(const std::string& origin, const CssCtx& cx) {
    std::string t = ":root{";
    for (std::map<std::string, std::string>::const_iterator i = cx.vars.begin(); i != cx.vars.end(); ++i) {
        if (t.size() > 6) t += ';';
        t += i->second;
    }
    t += '}';
    std::string f = ctx_file(origin), tmp = f + ".tmp";
    if (write_file(tmp, t.data(), t.size())) rename(tmp.c_str(), f.c_str());
}

static CssCtx& ctx_for(const std::string& origin) {
    for (size_t i = 0; i < css_ctx.size(); i++)
        if (css_ctx[i].first == origin) {
            if (i + 1 != css_ctx.size()) std::swap(css_ctx[i], css_ctx.back());
            return css_ctx.back().second;
        }
    if (css_ctx.size() >= 8) css_ctx.erase(css_ctx.begin());
    css_ctx.push_back(std::make_pair(origin, CssCtx()));
    std::string saved;
    if (!origin.empty() && read_file(ctx_file(origin), saved)) {
        utimes(ctx_file(origin).c_str(), 0);
        ctx_add(css_ctx.back().second, saved);
    }
    return css_ctx.back().second;
}

static bool ident_ch(char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_'
        || (unsigned char)c >= 0x80;
}

// names in "var(--x" references
static void var_refs(const std::string& s, std::vector<std::string>& out) {
    for (size_t i = s.find("var("); i != std::string::npos; i = s.find("var(", i + 4)) {
        size_t j = i + 4;
        while (j < s.size() && (s[j] == ' ' || s[j] == '\n' || s[j] == '\t')) j++;
        if (j + 1 >= s.size() || s[j] != '-' || s[j + 1] != '-') continue;
        size_t k = j;
        while (k < s.size() && ident_ch(s[k])) k++;
        out.push_back(s.substr(j, k - j));
    }
}

// ":root{--a:v;--b:v}" (csslower's trailer) into the map; returns how many changed
static int ctx_add(CssCtx& cx, const std::string& t) {
    int changed = 0;
    size_t a = t.find('{'), b = t.rfind('}');
    if (a == std::string::npos || b == std::string::npos || b <= a) return 0;
    int depth = 0; size_t st = a + 1;
    for (size_t i = a + 1; i <= b; i++) {
        char c = t[i];
        if (c == '(' || c == '[') depth++;
        else if (c == ')' || c == ']') depth--;
        else if ((c == ';' && depth == 0) || i == b) {
            std::string d = t.substr(st, i - st);
            size_t colon = d.find(':');
            if (colon != std::string::npos && d.compare(0, 2, "--") == 0 && cx.vars.size() < 20000) {
                std::string& v = cx.vars[d.substr(0, colon)];
                if (v != d) { v = d; changed++; }
            }
            st = i + 1;
        }
    }
    return changed;
}

static std::string ctx_text(const CssCtx& cx, const std::string& src) {
    std::vector<std::string> todo;
    var_refs(src, todo);
    std::map<std::string, std::string> pick;
    while (!todo.empty()) {
        std::string n = todo.back(); todo.pop_back();
        if (pick.count(n)) continue;
        std::map<std::string, std::string>::const_iterator it = cx.vars.find(n);
        if (it == cx.vars.end()) continue;
        pick[n] = it->second;
        var_refs(it->second, todo);
        // a theme island's value for the same name (csslower: --esldark--<name>)
        if (n.compare(0, 10, "--esldark-") != 0) {
            std::map<std::string, std::string>::const_iterator dk = cx.vars.find("--esldark-" + n);
            if (dk != cx.vars.end() && !pick.count(dk->first)) {
                pick[dk->first] = dk->second;
                var_refs(dk->second, todo);
                std::map<std::string, std::string>::const_iterator sel = cx.vars.find("--esldarksel");
                if (sel != cx.vars.end()) pick[sel->first] = sel->second;
            }
        }
    }
    if (pick.empty()) return "";
    std::string t = ":root{";
    for (std::map<std::string, std::string>::iterator it = pick.begin(); it != pick.end(); ++it) {
        if (t.size() > 6) t += ';';
        t += it->second;
    }
    return t + "}";
}

static void hook_parse_sheet(void* parser, void* sheet, const WTFString* str, int line, void* map) {
    if (css_depth || !str || !str->impl || !str->impl->length || switched_off()) {
        orig_parse_sheet(parser, sheet, str, line, map);
        return;
    }
    // debug aid: a page's measuring script writes <style>/*eslog:...*/</style> to
    // report into the log (synchronous, and works where errors and requests can't)
    if (debug_on && str->impl->length > 8 && str->impl->data[0] == '/' && str->impl->data[1] == '*'
        && str->impl->data[2] == 'e' && str->impl->data[3] == 's' && str->impl->data[4] == 'l'
        && str->impl->data[5] == 'o' && str->impl->data[6] == 'g' && str->impl->data[7] == ':') {
        std::string t;
        utf16_to_utf8(str->impl->data + 2, str->impl->length - 2, t);
        size_t e = t.rfind("*/");
        if (e != std::string::npos) t.resize(e);
        logf("%s", t.c_str());
        orig_parse_sheet(parser, sheet, str, line, map);
        return;
    }
    if (exists(std::string(home_dir) + "/cssoff")) {   // after the log channel: A/B tests still report
        orig_parse_sheet(parser, sheet, str, line, map);
        return;
    }
    css_depth++;
    std::string src, out;
    utf16_to_utf8(str->impl->data, str->impl->length, src);
    bool ok = false;
    if (src.size() <= MAX_SRC) {
        std::string origin = sheet_origin(sheet);
        CssCtx& cx = ctx_for(origin);
        char nm[300]; snprintf(nm, sizeof nm, "css %.200s (%lu)", origin.c_str(), (unsigned long)src.size());
        std::string ctx = ctx_text(cx, src);
        std::string in = ctx.empty() ? src : ctx + CSS_SRC_MARK + src;
        ok = lower_with(css_bin_path, ".css", in, nm, out, CSS_TIMEOUT_MS);
        if (ok) {
            size_t rm = out.find(CSS_RT_MARK);
            if (rm != std::string::npos) {
                rt_queue(out.substr(rm + strlen(CSS_RT_MARK)));
                out.resize(rm);
            }
            size_t vm = out.find(CSS_VARS_MARK);
            if (vm != std::string::npos) {
                if (ctx_add(cx, out.substr(vm + strlen(CSS_VARS_MARK))) && !origin.empty()) ctx_save(origin, cx);
                out.resize(vm);
            }
        }
    }
    WTFString ns = { 0 };
    if (ok) wtf_from_utf8(&ns, out.data(), out.size());
    if (ns.impl) {
        orig_parse_sheet(parser, sheet, &ns, line, map);
        wtf_deref(ns.impl);
    } else orig_parse_sheet(parser, sheet, str, line, map);
    css_depth--;
}

// Facebook refuses this browser by user agent ("not available on this browser",
// decided by the server). Asked for by the user (2026-12-12): for facebook.com and
// fbcdn.net only, WebKit::FrameLoaderClient::userAgent(const KURL&) answers with a
// KaiOS phone's string, which gets the light m.facebook.com. (An old iPhone's string
// gets m.facebook.com too, but a variant that renders as a broken narrow column even
// unlowered; KaiOS's renders properly.) Requests and
// navigator.userAgent both come through it, so the server and the page's scripts
// agree. Off with the Modern Polyfills switch, like everything else here. A file
// ua-facebook in the eslower folder replaces the string (for trying others).
typedef void (*UserAgentFn)(WTFString* ret, void* client, const void* kurl);
static const unsigned OFF_USERAGENT = 0x724e38;
static UserAgentFn orig_user_agent;
static const char* FB_UA = "Mozilla/5.0 (Mobile; Nokia_8110_4G; rv:48.0) Gecko/48.0 Firefox/48.0 KAIOS/2.5";

static bool host_is(const std::string& host, const char* dom) {
    size_t n = strlen(dom);
    return host.size() >= n && host.compare(host.size() - n, n, dom) == 0
        && (host.size() == n || host[host.size() - n - 1] == '.');
}

static bool facebook_url(const void* kurl) {
    const WTFStringImpl* impl = kurl ? *(WTFStringImpl* const*)kurl : 0;   // KURL: String m_string first
    if (!impl || !impl->length || impl->length > 4096) return false;
    std::string u;
    utf16_to_utf8(impl->data, impl->length > 300 ? 300 : impl->length, u);
    size_t p = u.find("://");
    if (p == std::string::npos) return false;
    size_t e = u.find_first_of("/:?#", p + 3);
    std::string host = u.substr(p + 3, e == std::string::npos ? std::string::npos : e - p - 3);
    size_t at = host.rfind('@');
    if (at != std::string::npos) host = host.substr(at + 1);
    for (size_t i = 0; i < host.size(); i++) host[i] = tolower((unsigned char)host[i]);
    return host_is(host, "facebook.com") || host_is(host, "fbcdn.net");
}

static void hook_user_agent(WTFString* ret, void* client, const void* kurl) {
    orig_user_agent(ret, client, kurl);
    if (!facebook_url(kurl) || switched_off()) return;
    static std::string ua;
    static time_t checked;
    time_t now = time(0);
    if (ua.empty() || now - checked > 10) {          // the override file, looked at every 10 s
        checked = now;
        std::string f;
        if (read_file(std::string(home_dir) + "/ua-facebook", f) && f.size() > 10 && f.size() < 512) {
            while (!f.empty() && (f[f.size() - 1] == '\n' || f[f.size() - 1] == '\r')) f.resize(f.size() - 1);
            ua = f;
        } else ua = FB_UA;
    }
    WTFString ns = { 0 };
    wtf_from_utf8(&ns, ua.data(), ua.size());
    if (!ns.impl) return;
    wtf_deref(ret->impl);
    ret->impl = ns.impl;
}

// Every page gets the polyfills, scripts or not. The polyfills ride on the
// Script::Compile hook above, so a page whose scripts are all type="module" (GitHub,
// since WebKit 534 skips those) or that has none never got them, nor dom.js's layout
// passes (flex-wrap). WebKit calls FrameLoader::dispatchDidClearWindowObjectInWorld
// for each new document's window (and again when V8 creates its context); after it,
// for the main world, the shim runs an empty script through
// ScriptController::executeScript. That compiles through Script::Compile in the
// page's own context, so ensure_polyfills() runs there, once per document, before
// any of the page's scripts. Main frame only: the pass costs ~0.9 s on the TouchPad,
// and pages carry many script-less iframes (ads); an iframe still gets the polyfills
// when a script of its own compiles, as before. Respects JavaScript being off
// (executeScript checks canExecuteScripts) and the Modern Polyfills switch.
typedef void (*DidClearFn)(void* loader, void* world);
typedef void* (*WorldFn)();
typedef bool (*IsMainFn)(void* loader);
typedef void (*ExecScriptFn)(unsigned* ret, void* controller, const WTFString* src, bool gesture, int xss);
static const unsigned OFF_DIDCLEAR = 0x3391e8, OFF_MAINWORLD = 0x5734a8, OFF_EXECSCRIPT = 0x71e3e8,
                      OFF_ISMAINFRAME = 0x338d34,   // FrameLoader::isLoadingMainFrame() const
                      FRAME_SCRIPT = 0x304;   // Frame::m_script (FrameLoader reads it at +772)
static DidClearFn orig_did_clear;
static WorldFn main_world;
static ExecScriptFn exec_script;
static IsMainFn is_main_frame;
static int clear_depth;

static void hook_did_clear(void* loader, void* world) {
    orig_did_clear(loader, world);
    if (clear_depth || !main_world || !exec_script || !is_main_frame || world != main_world()
        || !is_main_frame(loader) || switched_off()) return;
    void* frame = loader ? *(void**)loader : 0;         // FrameLoader: Frame* m_frame first
    if (!frame) return;
    clear_depth++;
    WTFString src = { 0 };
    wtf_from_utf8(&src, ";", 1);
    if (src.impl) {
        unsigned ret[2] = { 0, 0 };                     // ScriptValue: vtable, V8 handle
        long long t0 = debug_on ? now_ms() : 0;
        exec_script(ret, (char*)frame + FRAME_SCRIPT, &src, false, 0);
        if (ret[0]) ((void (*)(unsigned*))(*(void***)ret)[0])(ret);   // ~ScriptValue()
        wtf_deref(src.impl);
        if (debug_on) logf("page start: polyfill pass %ldms", (long)(now_ms() - t0));
    }
    clear_depth--;
}

// patch fn's first two words to jump to hook; the trampoline runs the two displaced
// (position-independent) instructions and goes on at fn+8
static void* patch_entry(unsigned* fn, void* hook, unsigned w0, unsigned w1, const char* what) {
    if (fn[0] != w0 || fn[1] != w1) { logf("%s: not the expected build, not hooking", what); return 0; }
    unsigned* t = (unsigned*)mmap(0, 4096, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (t == MAP_FAILED) return 0;
    t[0] = w0; t[1] = w1;
    t[2] = 0xe51ff004;                 // ldr pc, [pc, #-4]  -> t[3]
    t[3] = (unsigned)(fn + 2);
    __clear_cache((char*)t, (char*)(t + 4));
    unsigned long pg = (unsigned long)fn & ~4095UL;
    if (mprotect((void*)pg, 8192, PROT_READ | PROT_WRITE | PROT_EXEC)) { logf("%s: mprotect failed", what); return 0; }
    fn[1] = (unsigned)hook;
    fn[0] = 0xe51ff004;                // ldr pc, [pc, #-4]  -> fn[1]
    __clear_cache((char*)fn, (char*)(fn + 2));
    mprotect((void*)pg, 8192, PROT_READ | PROT_EXEC);
    logf("%s hooked", what);
    return t;
}

// Viewport (fix B). BrowserServer tells the browser's adapter the page's viewport
// (MetaViewportSet) and then every contents size (ContentsSizeChanged); the adapter
// zooms to window width / contents width and never uses the page's initial scale. So
// a page laid out for the device (width=device-width, initial-scale=1) that has one
// element sticking out past the window opened zoomed out to fit it (apple.com at 0.25).
// Current browsers open such a page at its declared size. Here: once a page declared a
// layout width or scale, the contents width reported to the adapter is never more
// than that layout width, so it opens (and stays) at the page's own scale. What sticks
// out is cut off, as overflow-x:hidden would. Pages without a viewport tag, or whose
// tag sets neither width nor scale, are fitted to their contents as before.
// The three senders are in the BrowserServer executable (non-PIE, fixed addresses);
// calls to them are direct, so they're patched at load like the WebKit hooks.
typedef void (*LoadStartedFn)(void* self, void* proxy);
typedef void (*ContentsSizeFn)(void* self, void* proxy, int w, int h);
typedef void (*MetaViewportFn)(void* self, void* proxy, double is, double mn, double mx, int w, int h, bool us);
static const unsigned BS_LOADSTARTED = 0x1f640, BS_CONTENTSSIZE = 0x1fb68, BS_METAVIEWPORT = 0x201a4,
                      BS_TITLEURL = 0x200e4;   // msgTitleAndUrlChanged
// Debug aid: with the debug file present, a page title starting "eslog:" is written to
// the log. A measuring script can report through document.title on sites that swallow
// uncaught errors (GitHub) and where no request can leave the page.
typedef void (*TitleFn)(void* self, void* proxy, const char* title, const char* url, bool back, bool fwd);
static TitleFn orig_title_changed;
static void hook_title_changed(void* self, void* proxy, const char* title, const char* url, bool back, bool fwd) {
    if (debug_on && title && !strncmp(title, "eslog:", 6)) logf("%s", title);
    orig_title_changed(self, proxy, title, url, back, fwd);
}
static LoadStartedFn orig_load_started;
static ContentsSizeFn orig_contents_size;
static MetaViewportFn orig_meta_viewport;
struct VpPage { void* proxy; int width; };
static VpPage vp_pages[16];

static VpPage* vp_find(void* proxy, bool make) {
    for (int i = 0; i < 16; i++) if (vp_pages[i].proxy == proxy) return &vp_pages[i];
    if (!make) return 0;
    for (int i = 0; i < 16; i++) if (!vp_pages[i].proxy) { vp_pages[i].proxy = proxy; return &vp_pages[i]; }
    vp_pages[0].proxy = proxy; return &vp_pages[0];
}

static void hook_load_started(void* self, void* proxy) {
    VpPage* p = vp_find(proxy, false);
    if (p) p->proxy = 0;                                  // a new page: its own tag decides
    orig_load_started(self, proxy);
}

static void hook_meta_viewport(void* self, void* proxy, double is, double mn, double mx, int w, int h, bool us) {
    // BrowserServer sends initial 0.25 (its default minimum) when the tag gave no
    // scale, and a width of window/0.25 when it gave no width either
    bool declared = is > 0.2501 || (w > 0 && w < 2048);
    VpPage* p = vp_find(proxy, declared);
    if (p) { if (declared) p->width = w; else p->proxy = 0; }
    if (debug_on) logf("viewport: initial %.2f min %.2f max %.2f width %d%s", is, mn, mx, w, declared ? " (kept)" : "");
    orig_meta_viewport(self, proxy, is, mn, mx, w, h, us);
}

static void hook_contents_size(void* self, void* proxy, int w, int h) {
    VpPage* p = vp_find(proxy, false);
    if (p && p->width > 0 && w > p->width && !switched_off()) {
        static int last_w = -1;   // once per new width: GitHub reports hundreds of resizes
        if (debug_on && w != last_w) logf("viewport: contents %d wide, reported as %d", w, p->width);
        last_w = w;
        w = p->width;
    }
    orig_contents_size(self, proxy, w, h);
}

static void install_viewport_hooks() {
    char exe[256]; ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
    if (n <= 0) return;
    exe[n] = 0;
    if (!strstr(exe, "/BrowserServer")) return;
    orig_load_started = (LoadStartedFn)patch_entry((unsigned*)BS_LOADSTARTED, (void*)hook_load_started,
                                                   0xe92d4010, 0xe1a00001, "viewport: load started");
    orig_contents_size = (ContentsSizeFn)patch_entry((unsigned*)BS_CONTENTSSIZE, (void*)hook_contents_size,
                                                     0xe92d41f0, 0xe1a00001, "viewport: contents size");
    orig_meta_viewport = (MetaViewportFn)patch_entry((unsigned*)BS_METAVIEWPORT, (void*)hook_meta_viewport,
                                                     0xe92d4ff0, 0xe24dd014, "viewport: meta viewport");
    if (!orig_load_started || !orig_contents_size || !orig_meta_viewport) logf("viewport: hooks incomplete");
    if (debug_on)
        orig_title_changed = (TitleFn)patch_entry((unsigned*)BS_TITLEURL, (void*)hook_title_changed,
                                                  0xe92d47f0, 0xe1a00001, "debug: eslog titles");
}

// debug only: who suspends a document's timers and other active DOM objects
// (GitHub loads lost every timer set before ~15 s: suspended, never resumed)
typedef void (*CtxFn)(void* ctx);
static CtxFn orig_suspend_ado, orig_resume_ado;
static unsigned long wk_base;
static void hook_suspend_ado(void* ctx) {
    logf("suspendActiveDOMObjects ctx %p from +%lx", ctx, (unsigned long)__builtin_return_address(0) - wk_base);
    orig_suspend_ado(ctx);
}
static void hook_resume_ado(void* ctx) {
    logf("resumeActiveDOMObjects ctx %p from +%lx", ctx, (unsigned long)__builtin_return_address(0) - wk_base);
    orig_resume_ado(ctx);
}

static void install_css_hook() {
    FILE* f = fopen("/proc/self/maps", "r");
    if (!f) return;
    char line[512]; unsigned long base = 0;
    while (fgets(line, sizeof line, f)) {
        unsigned long lo, off; char perm[8];
        if (strstr(line, "/libWebKitLuna.so") && sscanf(line, "%lx-%*x %7s %lx", &lo, perm, &off) == 3 && off == 0) { base = lo; break; }
    }
    fclose(f);
    if (!base) return;                                     // not a WebKit process
    unsigned* fn = (unsigned*)(base + OFF_PARSESHEET);
    unsigned* fu = (unsigned*)(base + OFF_FROMUTF8);
    if (fn[0] != 0xe92d41f0 || fn[1] != 0xe59f50cc || fu[0] != 0xe92d40f0) {
        logf("css hook: libWebKitLuna not the expected build, not hooking");
        return;
    }
    unsigned lit = *(unsigned*)((char*)fn + 4 + 8 + 204);   // the literal fn[1] loads
    // trampoline: the two displaced instructions, then back to fn+8
    unsigned* t = (unsigned*)mmap(0, 4096, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (t == MAP_FAILED) return;
    t[0] = 0xe92d41f0;                 // push {r4-r8, lr}
    t[1] = 0xe59f5004;                 // ldr r5, [pc, #4]   -> t[4]
    t[2] = 0xe59ff004;                 // ldr pc, [pc, #4]   -> t[5]
    t[3] = 0;
    t[4] = lit;
    t[5] = (unsigned)(fn + 2);
    __clear_cache((char*)t, (char*)(t + 6));
    orig_parse_sheet = (ParseSheetFn)t;
    wtf_from_utf8 = (FromUTF8Fn)fu;
    wtf_impl_dtor = (ImplDtorFn)(base + OFF_IMPLDTOR);
    if (((unsigned*)(base + OFF_BASEURL))[2] == 0xe1a00001) {      // mov r0, r1 (checked)
        wtf_base_url = (BaseURLFn)(base + OFF_BASEURL);
        wtf_kurl_dtor = (KURLDtorFn)(base + OFF_KURLDTOR);
    }
    unsigned long pg = (unsigned long)fn & ~4095UL;
    if (mprotect((void*)pg, 8192, PROT_READ | PROT_WRITE | PROT_EXEC)) { logf("css hook: mprotect failed"); return; }
    fn[1] = (unsigned)hook_parse_sheet;
    fn[0] = 0xe51ff004;                // ldr pc, [pc, #-4]  -> fn[1]
    __clear_cache((char*)fn, (char*)(fn + 2));
    mprotect((void*)pg, 8192, PROT_READ | PROT_EXEC);
    logf("css hook installed (libWebKitLuna at %08lx)", base);
    // push {r4-sl,fp,lr}; sub sp, sp, #148
    orig_user_agent = (UserAgentFn)patch_entry((unsigned*)(base + OFF_USERAGENT), (void*)hook_user_agent,
                                               0xe92d4ff0, 0xe24dd094, "facebook user agent");
    // push {r4, r5, r6, lr}; mov r4, r0
    main_world = (WorldFn)(base + OFF_MAINWORLD);
    exec_script = (ExecScriptFn)(base + OFF_EXECSCRIPT);
    is_main_frame = (IsMainFn)(base + OFF_ISMAINFRAME);
    if (((unsigned*)exec_script)[0] == 0xe3530000 && ((unsigned*)exec_script)[1] == 0xe92d4ff0
        && ((unsigned*)is_main_frame)[2] == 0xe3500000)        // cmp r0, #0
        orig_did_clear = (DidClearFn)patch_entry((unsigned*)(base + OFF_DIDCLEAR), (void*)hook_did_clear,
                                                 0xe92d4070, 0xe1a04000, "page-start polyfills");
    else logf("page-start polyfills: executeScript not the expected build, not hooking");
    if (debug_on) {
        wk_base = base;
        // push {r4, r5, r6, lr}; ldrb r3, [r0, #93]
        orig_suspend_ado = (CtxFn)patch_entry((unsigned*)(base + 0x10488c), (void*)hook_suspend_ado,
                                              0xe92d4070, 0xe5d0305d, "debug: suspendActiveDOMObjects");
        orig_resume_ado = (CtxFn)patch_entry((unsigned*)(base + 0x104a3c), (void*)hook_resume_ado,
                                             0xe92d4070, 0xe5d0305d, "debug: resumeActiveDOMObjects");
    }
}

__attribute__((constructor)) static void esl_ctor() {
    cfg_init();
    install_css_hook();
    install_viewport_hooks();
}
