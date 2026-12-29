use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Command, Output, Stdio};

use cotouch_core::schema::{NodeKind, NodeRole};
use cotouch_core::{index_workspace, Store};
use serde_json::{json, Value};

fn cotouch_bin() -> &'static str {
    env!("CARGO_BIN_EXE_cotouch")
}

fn write_file(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dir");
    }
    fs::write(full, content).expect("write file");
}

fn run_git(repo: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .output()
        .expect("run git");
    assert!(
        out.status.success(),
        "git {args:?} failed:\nstdout={}\nstderr={}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).into_owned()
}

fn init_git_repo(repo: &Path) {
    fs::create_dir_all(repo).expect("create repo dir");
    run_git(repo, &["init", "-q"]);
    run_git(repo, &["config", "user.email", "task0@example.com"]);
    run_git(repo, &["config", "user.name", "Task0"]);
}

fn run_cotouch(repo: &Path, args: &[&str]) -> Output {
    Command::new(cotouch_bin())
        .current_dir(repo)
        .args(args)
        .output()
        .expect("run cotouch")
}

fn call_mcp(
    stdin: &mut impl Write,
    reader: &mut BufReader<impl std::io::Read>,
    id: i64,
    tool: &str,
    args: Value,
) -> Value {
    let msg = json!({
        "jsonrpc": "2.0",
        "id": id,
        "method": "tools/call",
        "params": { "name": tool, "arguments": args }
    });
    writeln!(stdin, "{msg}").expect("write rpc");
    stdin.flush().expect("flush rpc");
    let mut line = String::new();
    reader.read_line(&mut line).expect("read rpc");
    serde_json::from_str(&line).expect("parse rpc json")
}

fn has_finding(val: &Value, sev: &str, code: &str, target_substr: &str) -> bool {
    val["findings"].as_array().is_some_and(|arr| {
        arr.iter().any(|f| {
            f["severity"].as_str() == Some(sev)
                && f["code"].as_str() == Some(code)
                && f["target_file"]
                    .as_str()
                    .is_some_and(|t| t.contains(target_substr))
        })
    })
}

fn query_node(store: &Store, node_id: &str) -> Option<(NodeKind, NodeRole)> {
    store
        .conn()
        .query_row(
            "SELECT kind, role FROM nodes WHERE node_id = ?1",
            [node_id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .ok()
}

#[test]
fn test_check_base_range_target_stem_cotouch_ack_and_clean_spring_service_nodes() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path().join("shop");
    init_git_repo(&repo);

    // Commit 1: clean baseline with Spring beans, Mapper/XML, Entity, and two table writers
    write_file(
        &repo,
        "db/migration/V1__init.sql",
        "CREATE TABLE trade_order (id BIGINT PRIMARY KEY, status VARCHAR(32) NOT NULL);\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/trade/TradeOrderDO.java",
        "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableName;\n@TableName(\"trade_order\")\npublic class TradeOrderDO {\n  private Long id;\n  private String status;\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/trade/OrderMapper.java",
        "package acme.trade;\nimport org.apache.ibatis.annotations.Mapper;\n@Mapper\npublic interface OrderMapper {\n  int updateStatus(TradeOrderDO row);\n}\n",
    );
    write_file(
        &repo,
        "src/main/resources/mapper/OrderMapper.xml",
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<mapper namespace=\"acme.trade.OrderMapper\">\n  <update id=\"updateStatus\">UPDATE trade_order SET status = #{status} WHERE id = #{id}</update>\n</mapper>\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/trade/OrderService.java",
        "package acme.trade;\nimport org.springframework.stereotype.Service;\n@Service\npublic class OrderService {\n  private final OrderMapper orderMapper;\n  public OrderService(OrderMapper orderMapper) { this.orderMapper = orderMapper; }\n  public void cancelOrder(Long id) {\n    TradeOrderDO row = new TradeOrderDO();\n    int flag = 1;\n    orderMapper.updateStatus(row);\n  }\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/trade/IOrderSync.java",
        "package acme.trade;\npublic interface IOrderSync { void sync(); }\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/trade/OrderSyncServiceImpl.java",
        "package acme.trade;\nimport org.springframework.stereotype.Service;\n@Service\npublic class OrderSyncServiceImpl implements IOrderSync {\n  @Override public void sync() {}\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/job/OrderExpireJob.java",
        "package acme.job;\nimport acme.trade.OrderMapper;\nimport acme.trade.TradeOrderDO;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n@Component\npublic class OrderExpireJob {\n  private final OrderMapper orderMapper;\n  public OrderExpireJob(OrderMapper orderMapper) { this.orderMapper = orderMapper; }\n  @Scheduled(cron = \"0 */5 * * * ?\")\n  public void closeExpired() {\n    orderMapper.updateStatus(new TradeOrderDO());\n  }\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/job/OtherSweepJob.java",
        "package acme.job;\nimport acme.trade.OrderMapper;\nimport acme.trade.TradeOrderDO;\nimport org.springframework.stereotype.Component;\n@Component\npublic class OtherSweepJob {\n  private final OrderMapper orderMapper;\n  public OtherSweepJob(OrderMapper orderMapper) { this.orderMapper = orderMapper; }\n  public void sweep() {\n    orderMapper.updateStatus(new TradeOrderDO());\n  }\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/web/OrderController.java",
        "package acme.web;\nimport org.springframework.web.bind.annotation.RestController;\n@RestController\npublic class OrderController {\n  private String version;\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/aop/OrderAuditAspect.java",
        "package acme.aop;\nimport org.aspectj.lang.annotation.Around;\nimport org.aspectj.lang.annotation.Aspect;\nimport org.springframework.stereotype.Component;\n@Aspect\n@Component\npublic class OrderAuditAspect {\n  private boolean active;\n  @Around(\"execution(* acme.trade.OrderService.*(..))\")\n  public Object audit() { return null; }\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/cfg/CacheConfig.java",
        "package acme.cfg;\nimport org.springframework.context.annotation.Configuration;\n@Configuration\npublic class CacheConfig {\n  private int ttlSeconds;\n}\n",
    );
    write_file(
        &repo,
        "src/main/java/acme/dao/ItemMapper.java",
        "package acme.dao;\nimport org.apache.ibatis.annotations.Mapper;\n@Mapper\npublic interface ItemMapper {}\n",
    );
    write_file(
        &repo,
        "src/main/resources/mapper/ItemMapper.xml",
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<mapper namespace=\"acme.dao.ItemMapper\"></mapper>\n",
    );
    run_git(&repo, &["add", "-A"]);
    run_git(&repo, &["commit", "-qm", "commit 1: baseline"]);
    let root_sha = run_git(&repo, &["rev-parse", "HEAD"]).trim().to_string();

    // Verify real root commit safety on single-commit repo (must NOT crash and must inspect root commit)
    for base in [
        "HEAD~1".to_string(),
        format!("{root_sha}~1"),
        format!("{root_sha}~1..{root_sha}"),
    ] {
        let root_base = run_cotouch(
            &repo,
            &[
                "--root",
                repo.to_str().unwrap(),
                "check",
                "--base",
                &base,
                "--json",
            ],
        );
        assert!(
            root_base.status.success(),
            "root commit --base {base} must not crash: stderr={}",
            String::from_utf8_lossy(&root_base.stderr)
        );
        let root_json: Value = serde_json::from_slice(&root_base.stdout).expect("parse root json");
        assert!(
            root_json["touched_files"].as_array().is_some_and(|arr| {
                arr.iter()
                    .any(|f| f.as_str().is_some_and(|s| s.ends_with("OrderService.java")))
            }),
            "root commit --base {base} must inspect root commit diff: {root_json}"
        );
    }

    // Typo / nonexistent refs MUST fail loudly (never silent false-green exit 0)
    for bad_ref in ["mainn", "deadbeef~1..deadbeef"] {
        let bad_out = run_cotouch(
            &repo,
            &[
                "--root",
                repo.to_str().unwrap(),
                "check",
                "--base",
                bad_ref,
                "--strict",
                "--json",
            ],
        );
        assert!(
            !bad_out.status.success(),
            "nonexistent --base '{bad_ref}' must exit non-zero, got stdout={}",
            String::from_utf8_lossy(&bad_out.stdout)
        );
    }

    // 3. Verify clean Spring bean nodes (no spurious NodeRole::Dto type:* or unresolved AOP stub nodes)
    let store = index_workspace(&repo, &[]).expect("index repo");
    assert_eq!(
        query_node(&store, "type:TradeOrderDO"),
        Some((NodeKind::TypeContract, NodeRole::Entity))
    );
    let aop_dst: String = store
        .conn()
        .query_row(
            "SELECT dst_id FROM edges WHERE src_id = 'aspect:src/main/java/acme/aop/OrderAuditAspect.java::OrderAuditAspect' AND relation = 'ADVISES_AOP'",
            [],
            |r| r.get(0),
        )
        .expect("ADVISES_AOP edge must exist");
    assert_eq!(
        aop_dst, "file:src/main/java/acme/trade/OrderService.java",
        "AOP edge targeting pure @Service bean must target file:* rather than creating unresolved type:* Dto placeholder"
    );
    assert!(
        query_node(&store, "file:src/main/java/acme/trade/OrderService.java").is_some(),
        "OrderService file node must exist"
    );
    assert!(
        query_node(
            &store,
            "fn:src/main/java/acme/trade/OrderService.java::OrderService.cancelOrder"
        )
        .is_some(),
        "OrderService.cancelOrder fn node must exist"
    );
    for pure_bean in [
        "type:OrderService",
        "type:OrderExpireJob",
        "type:OrderController",
        "type:OrderAuditAspect",
        "type:CacheConfig",
    ] {
        assert!(
            query_node(&store, pure_bean).is_none(),
            "pure Spring bean must not emit redundant TypeContract node {pure_bean}: {:?}",
            query_node(&store, pure_bean)
        );
    }
    if let Some((_, role)) = query_node(&store, "type:OrderSyncServiceImpl") {
        assert_ne!(
            role,
            NodeRole::Dto,
            "OrderSyncServiceImpl must not be NodeRole::Dto"
        );
    }

    // Commit 2 (HEAD~1): introduce a HIGH break (with target-stem & rule cotouch-ack that MUST NOT suppress HIGH)
    write_file(
        &repo,
        "src/main/java/acme/dao/ItemMapper.java",
        "package acme.dao;\nimport org.apache.ibatis.annotations.Mapper;\n@Mapper\npublic interface ItemMapper {\n  int findItem(Long id);\n}\n",
    );
    write_file(
        &repo,
        "src/main/resources/mapper/ItemMapper.xml",
        "<!-- cotouch-ack: ItemMapper, UNBOUND_MAPPER_XML_METHOD -->\n<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<mapper namespace=\"acme.dao.ItemMapper\"></mapper>\n",
    );
    run_git(&repo, &["add", "-A"]);
    run_git(&repo, &["commit", "-qm", "commit 2: high break"]);
    let commit2_sha = run_git(&repo, &["rev-parse", "HEAD"]).trim().to_string();

    // Commit 3 (HEAD): edit OrderService.cancelOrder -> triggers MEDIUM BYPASS_WRITER_UNTOUCHED on OrderExpireJob & OtherSweepJob
    write_file(
        &repo,
        "src/main/java/acme/trade/OrderService.java",
        "package acme.trade;\nimport org.springframework.stereotype.Service;\n@Service\npublic class OrderService {\n  private final OrderMapper orderMapper;\n  public OrderService(OrderMapper orderMapper) { this.orderMapper = orderMapper; }\n  public void cancelOrder(Long id) {\n    TradeOrderDO row = new TradeOrderDO();\n    int flag = 2;\n    orderMapper.updateStatus(row);\n  }\n}\n",
    );
    run_git(&repo, &["add", "-A"]);
    run_git(&repo, &["commit", "-qm", "commit 3: bypass writer edit"]);

    // 1. Verify `cotouch check --base HEAD~1 --json` inspects ONLY HEAD~1..HEAD (MEDIUM only, no HIGH from commit 2)
    let out_h1 = run_cotouch(
        &repo,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--base",
            "HEAD~1",
            "--json",
        ],
    );
    assert!(
        out_h1.status.success(),
        "check --base HEAD~1 failed: stderr={}",
        String::from_utf8_lossy(&out_h1.stderr)
    );
    let json_h1: Value = serde_json::from_slice(&out_h1.stdout).expect("parse json_h1");
    assert_eq!(
        json_h1["high_count"], 0,
        "HEAD~1..HEAD must have 0 HIGH: {json_h1}"
    );
    assert!(
        has_finding(
            &json_h1,
            "MEDIUM",
            "BYPASS_WRITER_UNTOUCHED",
            "OrderExpireJob.java"
        ),
        "HEAD~1..HEAD must report BYPASS_WRITER_UNTOUCHED for OrderExpireJob.java: {json_h1}"
    );
    assert!(
        !has_finding(
            &json_h1,
            "HIGH",
            "UNBOUND_MAPPER_XML_METHOD",
            "ItemMapper.xml"
        ),
        "HEAD~1..HEAD must NOT include commit 2 HIGH break: {json_h1}"
    );

    // Single commit SHA `<sha>` converts to `<sha>..HEAD` (same scope as HEAD~1..HEAD here)
    let out_sha = run_cotouch(
        &repo,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--base",
            &commit2_sha,
            "--json",
        ],
    );
    assert!(out_sha.status.success());
    let json_sha: Value = serde_json::from_slice(&out_sha.stdout).expect("parse json_sha");
    assert_eq!(
        json_sha["high_count"], 0,
        "<commit2>..HEAD must have 0 HIGH: {json_sha}"
    );
    assert!(has_finding(
        &json_sha,
        "MEDIUM",
        "BYPASS_WRITER_UNTOUCHED",
        "OrderExpireJob.java"
    ));

    // Explicit range `HEAD~2..HEAD` includes Commit 2 HIGH break (proving HIGH cannot be suppressed)
    let out_h2 = run_cotouch(
        &repo,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--base",
            "HEAD~2..HEAD",
            "--strict",
            "--json",
        ],
    );
    assert_eq!(
        out_h2.status.code(),
        Some(1),
        "HEAD~2..HEAD --strict must exit 1 on HIGH"
    );
    let json_h2: Value = serde_json::from_slice(&out_h2.stdout).expect("parse json_h2");
    assert!(
        has_finding(
            &json_h2,
            "HIGH",
            "UNBOUND_MAPPER_XML_METHOD",
            "ItemMapper.xml"
        ),
        "target-stem/rule cotouch-ack must NEVER suppress HIGH: {json_h2}"
    );

    // Real root commit replay `<root_sha>~1` across multi-commit repo succeeds cleanly via show+diff
    let root_replay = run_cotouch(
        &repo,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--base",
            &format!("{root_sha}~1"),
            "--json",
        ],
    );
    assert!(
        root_replay.status.success(),
        "multi-commit root replay --base {root_sha}~1 must succeed: stderr={}",
        String::from_utf8_lossy(&root_replay.stderr)
    );
    let root_replay_json: Value =
        serde_json::from_slice(&root_replay.stdout).expect("parse root_replay");
    assert!(
        has_finding(
            &root_replay_json,
            "HIGH",
            "UNBOUND_MAPPER_XML_METHOD",
            "ItemMapper.xml"
        ),
        "root replay must include commit 2 HIGH break: {root_replay_json}"
    );

    // Flag injection rejected
    for bad in ["--output=evil", "-p", "HEAD~1..--output=evil"] {
        let rej = run_cotouch(
            &repo,
            &["--root", repo.to_str().unwrap(), "check", "--base", bad],
        );
        assert!(
            !rej.status.success(),
            "unsafe --base '{bad}' must be rejected"
        );
    }

    // 2. Add `// cotouch-ack: OrderExpireJob (unrelated OtherSweepJob)` in TradeOrderService ->
    //    suppresses OrderExpireJob ONLY (suppressed_count == 1), NOT OtherSweepJob, and never HIGH.
    //    Also test newline boundary: mention `OtherSweepJob` on the line AFTER cotouch-ack.
    write_file(
        &repo,
        "src/main/java/acme/trade/OrderService.java",
        "package acme.trade;\nimport org.springframework.stereotype.Service;\n@Service\npublic class OrderService {\n  private final OrderMapper orderMapper;\n  public OrderService(OrderMapper orderMapper) { this.orderMapper = orderMapper; }\n  public void cancelOrder(Long id) {\n    TradeOrderDO row = new TradeOrderDO();\n    int flag = 3; // cotouch-ack: OrderExpireJob (unlike OtherSweepJob)\n    String note = \"OtherSweepJob\";\n    orderMapper.updateStatus(row);\n  }\n}\n",
    );
    run_git(&repo, &["add", "-A"]);
    run_git(
        &repo,
        &["commit", "-qm", "commit 4: target-stem cotouch-ack"],
    );

    let out_ack = run_cotouch(
        &repo,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--base",
            "HEAD~2",
            "--json",
        ],
    );
    assert!(out_ack.status.success());
    let json_ack: Value = serde_json::from_slice(&out_ack.stdout).expect("parse json_ack");
    assert!(
        !has_finding(
            &json_ack,
            "MEDIUM",
            "BYPASS_WRITER_UNTOUCHED",
            "OrderExpireJob.java"
        ),
        "target-stem cotouch-ack must suppress OrderExpireJob.java: {json_ack}"
    );
    assert!(
        has_finding(
            &json_ack,
            "MEDIUM",
            "BYPASS_WRITER_UNTOUCHED",
            "OtherSweepJob.java"
        ),
        "cotouch-ack must NOT bleed past '(' or newline into OtherSweepJob: {json_ack}"
    );
    assert_eq!(
        json_ack["suppressed_count"], 1,
        "expected suppressed_count == 1: {json_ack}"
    );

    // MCP `cotouch_check` supports `"base"` and rejects flag injection
    let mut child = Command::new(cotouch_bin())
        .current_dir(&repo)
        .args(["--root", repo.to_str().unwrap(), "mcp"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("spawn mcp");
    let mut stdin = child.stdin.take().expect("mcp stdin");
    let mut reader = BufReader::new(child.stdout.take().expect("mcp stdout"));
    let mcp_ok = call_mcp(
        &mut stdin,
        &mut reader,
        1,
        "cotouch_check",
        json!({ "base": "HEAD~2" }),
    );
    assert_eq!(mcp_ok["result"]["isError"], json!(false), "{mcp_ok}");
    let mcp_txt = mcp_ok["result"]["content"][0]["text"].as_str().unwrap();
    assert!(
        mcp_txt.contains("scope=base (HEAD~2..HEAD)") && mcp_txt.contains("acked=1"),
        "MCP cotouch_check must report base range and acked count: {mcp_txt}"
    );
    let mcp_bad = call_mcp(
        &mut stdin,
        &mut reader,
        2,
        "cotouch_check",
        json!({ "base": "--output=evil" }),
    );
    assert_eq!(mcp_bad["result"]["isError"], json!(true), "{mcp_bad}");
    drop(stdin);
    let _ = child.wait();

    // 4. `cotouch hook pre-edit` and `cotouch hook post-edit` exit 0 cleanly
    for stage in ["pre-edit", "post-edit"] {
        let hook = run_cotouch(&repo, &["--root", repo.to_str().unwrap(), "hook", stage]);
        assert!(
            hook.status.success(),
            "cotouch hook {stage} must exit 0: stderr={}",
            String::from_utf8_lossy(&hook.stderr)
        );
        assert!(
            String::from_utf8_lossy(&hook.stdout).contains("[cotouch ledger]"),
            "cotouch hook {stage} must print ledger footer"
        );
    }
}
