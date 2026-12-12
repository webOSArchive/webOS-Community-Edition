// v8check FILE...: compile each file with the device's own libv8 (2.5.9) and report
// ok, or the SyntaxError with line:column and context. Runs on the TouchPad.
#include <v8.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
using namespace v8;

static char* slurp(const char* p, long* n) {
    FILE* f = fopen(p, "rb"); if (!f) return 0;
    fseek(f, 0, SEEK_END); *n = ftell(f); fseek(f, 0, SEEK_SET);
    char* b = (char*)malloc(*n + 1); fread(b, 1, *n, f); b[*n] = 0; fclose(f);
    return b;
}

int main(int argc, char** argv) {
    int bad = 0;
    HandleScope hs;
    Persistent<Context> ctx = Context::New();
    Context::Scope cs(ctx);
    for (int i = 1; i < argc; i++) {
        long n; char* src = slurp(argv[i], &n);
        if (!src) { printf("%s: unreadable\n", argv[i]); bad++; continue; }
        HandleScope h2;
        TryCatch tc;
        struct timeval a, b; gettimeofday(&a, 0);
        Local<Script> s = Script::Compile(String::New(src, n), String::New(argv[i]));
        gettimeofday(&b, 0);
        long ms = (b.tv_sec - a.tv_sec) * 1000 + (b.tv_usec - a.tv_usec) / 1000;
        if (!s.IsEmpty()) { printf("%s: ok (%ld bytes, compile %ld ms)\n", argv[i], n, ms); free(src); continue; }
        bad++;
        String::Utf8Value ex(tc.Exception());
        Handle<Message> m = tc.Message();
        int line = m.IsEmpty() ? -1 : m->GetLineNumber();
        int col = m.IsEmpty() ? -1 : m->GetStartColumn();
        int pos = m.IsEmpty() ? -1 : m->GetStartPosition();
        printf("%s: %s at %d:%d (offset %d)\n", argv[i], *ex, line, col, pos);
        if (pos >= 0) {
            int s0 = pos > 120 ? pos - 120 : 0;
            printf("  ...%.*s<<HERE>>%.*s...\n", pos - s0, src + s0, 40, src + pos);
        }
        free(src);
    }
    ctx.Dispose();
    return bad ? 1 : 0;
}
