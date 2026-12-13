// eslshim: LD_PRELOADed into BrowserServer only. Interposes v8::Script::Compile
// (the 4-argument overload; the 3-argument one reaches it through the PLT).
//
// Fast path: compile as-is. Only when V8 2.5 throws a SyntaxError is the source
// lowered to ES5 by the eslower helper and compiled again. Lowered results are
// cached by SHA-256 of the source; sources eslower can't lower are remembered too.
// Once per page context the polyfill bundle runs before the page's first script.
//
// Paths (env overrides for development):
//   ESL_BIN      helper          default /usr/palm/eslower/eslower
//   ESL_POLY     polyfill file   default /usr/palm/eslower/polyfill.js
//   ESL_CACHE    cache dir       default /var/cache/eslower
//   ESL_LOG      log file        default <cache dir>/eslower.log ("" = off)
// BrowserServer runs as uid 1000: its upstart job creates the cache dir for it.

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
static const long CACHE_CAP = 24L * 1024 * 1024;
static const int HELPER_TIMEOUT_MS = 60000;

static const char* envor(const char* k, const char* d) {
    const char* v = getenv(k);
    return v ? v : d;
}

static long now_ms() {
    struct timeval tv;
    gettimeofday(&tv, 0);
    return tv.tv_sec * 1000L + tv.tv_usec / 1000;
}

static void logf(const char* fmt, ...) {
    if (!log_path || !*log_path) return;
    struct stat st;
    if (stat(log_path, &st) == 0 && st.st_size > 512 * 1024) {   // keep the newest half-ish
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
static bool switched_off() {
    std::string p = std::string(cache_dir) + "/off";
    return exists(p);
}

static const char* css_bin_path;

static void cfg_init() {
    if (cache_dir) return;
    bin_path = envor("ESL_BIN", "/usr/palm/eslower/eslower");
    css_bin_path = envor("ESL_CSSBIN", "/usr/palm/eslower/csslower");
    poly_path = envor("ESL_POLY", "/usr/palm/eslower/polyfill.js");
    cache_dir = envor("ESL_CACHE", "/var/cache/eslower");
    static std::string dflt_log = std::string(cache_dir) + "/eslower.log";
    log_path = envor("ESL_LOG", dflt_log.c_str());
    mkdir(cache_dir, 0755);
}

static void init() {
    if (real_compile) return;
    cfg_init();
    real_compile = (CompileFn)dlsym(RTLD_NEXT,
        "_ZN2v86Script7CompileENS_6HandleINS_6StringEEEPNS_12ScriptOriginEPNS_10ScriptDataES3_");
    V8::AddMessageListener(on_message);
    V8::SetCaptureStackTraceForUncaughtExceptions(true, 6);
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
                       const std::string& name, std::string& out) {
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
    std::string in = base + ".in", tmp = base + ".tmp";
    if (!write_file(in, src.data(), src.size())) return false;
    long t0 = now_ms();
    pid_t pid = fork();
    if (pid == 0) {
        int i = open(in.c_str(), O_RDONLY);
        int o = open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
        int nul = open("/dev/null", O_WRONLY);
        if (i < 0 || o < 0) _exit(127);
        dup2(i, 0); dup2(o, 1);
        if (nul >= 0) dup2(nul, 2);
        for (int fd = 3; fd < 1024; fd++) close(fd);
        execl(bin, bin, (char*)0);
        _exit(127);
    }
    bool ok = false;
    if (pid > 0) {
        int status = 0;
        for (;;) {
            pid_t r = waitpid(pid, &status, WNOHANG);
            if (r == pid) { ok = WIFEXITED(status) && WEXITSTATUS(status) == 0; break; }
            if (r < 0 && errno == ECHILD) {     // SIGCHLD ignored: no status to read
                ok = false; break;
            }
            if (now_ms() - t0 > HELPER_TIMEOUT_MS) {
                kill(pid, SIGKILL);
                waitpid(pid, &status, 0);
                logf("timeout %s", name.c_str());
                break;
            }
            usleep(5000);
        }
    }
    unlink(in.c_str());
    if (ok && read_file(tmp, out) && !out.empty()) {
        rename(tmp.c_str(), js.c_str());
        logf("lowered %s %lu->%lu %ldms", name.c_str(), (unsigned long)src.size(),
             (unsigned long)out.size(), now_ms() - t0);
        trim_cache();
        return true;
    }
    unlink(tmp.c_str());
    write_file(bad, "", 0);
    logf("lower-failed %s %ldms", name.c_str(), now_ms() - t0);
    return false;
}

static bool lower(const std::string& src, const std::string& name, std::string& out) {
    return lower_with(bin_path, ".js", src, name, out);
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
    if (!poly_loaded) {
        poly_loaded = true;
        if (!read_file(poly_path, poly_src)) { poly_src.clear(); logf("no polyfill file %s", poly_path); }
    }
    g->Set(flag, True(), DontEnum);
    if (poly_src.empty()) return;
    TryCatch tc;
    ScriptOrigin o(String::New("eslower:polyfill.js"));
    Local<Script> s = real_compile(String::New(poly_src.data(), poly_src.size()), &o, 0, Handle<String>());
    if (!s.IsEmpty()) s->Run();
    if (tc.HasCaught()) {
        String::Utf8Value m(tc.Exception());
        logf("polyfill threw: %s", *m ? *m : "?");
    }
    // debugging: <cache>/probe.js, if present, runs in every page after the polyfills
    std::string probe;
    if (read_file(std::string(cache_dir) + "/probe.js", probe) && !probe.empty()) {
        TryCatch tp;
        ScriptOrigin po(String::New("eslower:probe.js"));
        Local<Script> ps = real_compile(String::New(probe.data(), probe.size()), &po, 0, Handle<String>());
        if (!ps.IsEmpty()) ps->Run();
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
    if (exists(std::string(cache_dir) + "/cssdebug"))
        logf("css origin: impl=%p len=%u url=%.120s", impl, impl ? impl->length : 0, u.c_str());
    size_t p = u.find("://");
    if (p == std::string::npos) return u.substr(0, u.find(':'));
    size_t e = u.find('/', p + 3);
    return u.substr(0, e);
}

// Global custom properties (:root etc.) a site's sheets defined, handed to its later
// sheets: var() in one file often refers to another. Kept per origin, in memory.
struct CssCtx { std::string text; std::vector<std::string> seen; };
static std::vector<std::pair<std::string, CssCtx> > css_ctx;
static const char* CSS_SRC_MARK = "\n/*@@eslsrc@@*/\n";
static const char* CSS_VARS_MARK = "\n/*@@eslvars@@*/\n";

static CssCtx& ctx_for(const std::string& origin) {
    for (size_t i = 0; i < css_ctx.size(); i++)
        if (css_ctx[i].first == origin) {
            if (i + 1 != css_ctx.size()) std::swap(css_ctx[i], css_ctx.back());
            return css_ctx.back().second;
        }
    if (css_ctx.size() >= 8) css_ctx.erase(css_ctx.begin());
    css_ctx.push_back(std::make_pair(origin, CssCtx()));
    return css_ctx.back().second;
}

static void hook_parse_sheet(void* parser, void* sheet, const WTFString* str, int line, void* map) {
    if (css_depth || !str || !str->impl || !str->impl->length || switched_off()
        || exists(std::string(cache_dir) + "/cssoff")) {
        orig_parse_sheet(parser, sheet, str, line, map);
        return;
    }
    css_depth++;
    std::string src, out;
    utf16_to_utf8(str->impl->data, str->impl->length, src);
    bool test = exists(std::string(cache_dir) + "/csstest");
    bool ok = false;
    if (test) { out = src + "\nbody{border:12px solid #f0f !important}\n"; ok = true; }
    else if (exists(css_bin_path) && src.size() <= MAX_SRC) {
        std::string origin = sheet_origin(sheet);
        CssCtx& cx = ctx_for(origin);
        char nm[300]; snprintf(nm, sizeof nm, "css %.200s (%lu)", origin.c_str(), (unsigned long)src.size());
        bool uses_vars = src.find("var(") != std::string::npos;
        std::string in = uses_vars && !cx.text.empty() ? cx.text + CSS_SRC_MARK + src : src;
        ok = lower_with(css_bin_path, ".css", in, nm, out);
        if (ok) {
            size_t vm = out.find(CSS_VARS_MARK);
            if (vm != std::string::npos) {
                char hex[65];
                sha256_hex((const unsigned char*)src.data(), src.size(), hex);
                bool seen = false;
                for (size_t i = 0; i < cx.seen.size(); i++) if (cx.seen[i] == hex) seen = true;
                if (!seen && cx.text.size() < 512 * 1024) {
                    cx.seen.push_back(hex);
                    cx.text += out.substr(vm + strlen(CSS_VARS_MARK));
                }
                out.resize(vm);
            }
        }
    } else logf("css %lu bytes (no csslower)", (unsigned long)src.size());
    WTFString ns = { 0 };
    if (ok) wtf_from_utf8(&ns, out.data(), out.size());
    if (ns.impl) {
        orig_parse_sheet(parser, sheet, &ns, line, map);
        wtf_deref(ns.impl);
    } else orig_parse_sheet(parser, sheet, str, line, map);
    css_depth--;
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
}

__attribute__((constructor)) static void esl_ctor() {
    cfg_init();
    if (switched_off()) return;
    install_css_hook();
}
