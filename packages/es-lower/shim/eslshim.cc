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

static void init() {
    if (real_compile) return;
    real_compile = (CompileFn)dlsym(RTLD_NEXT,
        "_ZN2v86Script7CompileENS_6HandleINS_6StringEEEPNS_12ScriptOriginEPNS_10ScriptDataES3_");
    bin_path = envor("ESL_BIN", "/usr/palm/eslower/eslower");
    poly_path = envor("ESL_POLY", "/usr/palm/eslower/polyfill.js");
    cache_dir = envor("ESL_CACHE", "/var/cache/eslower");
    static std::string dflt_log = std::string(cache_dir) + "/eslower.log";
    log_path = envor("ESL_LOG", dflt_log.c_str());
    mkdir(cache_dir, 0755);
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

// Lower src to ES5. Returns true with out filled, false if it can't be lowered.
static bool lower(const std::string& src, const std::string& name, std::string& out) {
    char hex[65];
    sha256_hex((const unsigned char*)src.data(), src.size(), hex);
    std::string base = std::string(cache_dir) + "/" + hex;
    std::string js = base + ".js", bad = base + ".bad";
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
        execl(bin_path, "eslower", (char*)0);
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
