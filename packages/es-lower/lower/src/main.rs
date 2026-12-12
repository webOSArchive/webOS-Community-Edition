// eslower: lower a classic (non-module) script to ES5. stdin -> stdout.
use std::io::{Read, Write};
use swc::config::{Config, IsModule, JscConfig, Options, JsMinifyOptions};
use swc::BoolOrDataConfig;
use swc::{try_with_handler, Compiler, HandlerOpts};
use swc_common::{sync::Lrc, util::take::Take, FileName, SourceMap, GLOBALS};
use swc_ecma_ast::{BlockStmt, CallExpr, EsVersion, Expr, ExprOrSpread, Ident, IfStmt, Lit, Stmt, Str};
use swc_ecma_visit::{visit_mut_pass, VisitMut, VisitMutWith};

// A BigInt literal (1n) has no ES5 form and fails the whole file. As BigInt("1") the
// file parses and only the code that really uses BigInt fails, when it runs.
struct BigIntCalls;
impl VisitMut for BigIntCalls {
    fn visit_mut_expr(&mut self, e: &mut Expr) {
        e.visit_mut_children_with(self);
        if let Expr::Lit(Lit::BigInt(b)) = e {
            let digits = b.value.to_string();
            *e = Expr::Call(CallExpr {
                callee: swc_ecma_ast::Callee::Expr(Box::new(Expr::Ident(Ident::new_no_ctxt("BigInt".into(), b.span)))),
                args: vec![ExprOrSpread { spread: None, expr: Box::new(Expr::Lit(Lit::Str(Str::from(digits)))) }],
                ..Default::default()
            });
        }
    }
}

// V8 2.5 (the TouchPad's) can't parse `if (a) do x; while (b); else y` (valid ES5:
// "Unexpected token else"). Bracing every if-branch that has an else avoids it and
// any other statement-in-if-else quirk; the meaning is unchanged.
struct BraceIfElse;
impl VisitMut for BraceIfElse {
    fn visit_mut_if_stmt(&mut self, n: &mut IfStmt) {
        n.visit_mut_children_with(self);
        if n.alt.is_some() && !matches!(*n.cons, Stmt::Block(_)) {
            let cons = std::mem::replace(&mut *n.cons, Stmt::dummy());
            *n.cons = Stmt::Block(BlockStmt { stmts: vec![cons], ..Default::default() });
        }
    }
}

fn main() {
    let t0 = std::time::Instant::now();
    let mut src = String::new();
    std::io::stdin().read_to_string(&mut src).expect("stdin");
    let cm: Lrc<SourceMap> = Default::default();
    let c = Compiler::new(cm.clone());
    let fm = cm.new_source_file(Lrc::new(FileName::Anon), src);
    let out = GLOBALS.set(&Default::default(), || {
        try_with_handler(cm.clone(), HandlerOpts::default(), |handler| {
            c.process_js_with_custom_pass(
                fm,
                None,
                handler,
                &Options {
                    config: Config {
                        jsc: JscConfig {
                            target: Some(EsVersion::Es5),
                            // helpers inline in each script: there is no module loader
                            external_helpers: false.into(),
                            minify: Some(JsMinifyOptions {
                                compress: BoolOrDataConfig::from_bool(false),
                                mangle: BoolOrDataConfig::from_bool(false),
                                ..Default::default()
                            }),
                            ..Default::default()
                        },
                        minify: true.into(),
                        is_module: Some(IsModule::Bool(false)),
                        ..Default::default()
                    },
                    ..Default::default()
                },
                Default::default(),
                |_| swc_ecma_ast::noop_pass(),
                |_| (visit_mut_pass(BigIntCalls), visit_mut_pass(BraceIfElse)),
            )
        })
    });
    match out {
        Ok(o) => {
            std::io::stdout().write_all(o.code.as_bytes()).unwrap();
            if std::env::var_os("ESLOWER_TIME").is_some() {
                let hwm = std::fs::read_to_string("/proc/self/status").unwrap_or_default()
                    .lines().find(|l| l.starts_with("VmHWM")).unwrap_or("").to_string();
                eprintln!("{} ms {}", t0.elapsed().as_millis(), hwm);
            }
        }
        Err(e) => {
            eprintln!("{:?}", e);
            std::process::exit(1);
        }
    }
}
