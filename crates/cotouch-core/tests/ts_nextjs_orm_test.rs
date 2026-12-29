use std::fs;
use std::path::Path;
use std::process::Command;

use cotouch_core::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRole};
use cotouch_core::{index_workspace, run_check, CheckOptions, Store};
use serde_json::Value;

fn write_file(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dir");
    }
    fs::write(full, content).expect("write file");
}

fn git(repo: &Path, args: &[&str]) {
    let status = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .status()
        .expect("run git");
    assert!(status.success(), "git {args:?} failed");
}

fn init_git_repo(repo: &Path) {
    git(repo, &["init", "-q"]);
    git(repo, &["config", "user.email", "test@example.com"]);
    git(repo, &["config", "user.name", "Test"]);
    git(repo, &["add", "-A"]);
    git(repo, &["commit", "-qm", "baseline"]);
}

fn node_exists(store: &Store, node_id: &str, kind: NodeKind) -> bool {
    store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = ?1 AND kind = ?2 AND file != ''",
            rusqlite::params![node_id, kind],
            |r| r.get::<_, i64>(0),
        )
        .expect("query node")
        > 0
}

fn node_meta(store: &Store, node_id: &str) -> Value {
    let raw: String = store
        .conn()
        .query_row(
            "SELECT meta_json FROM nodes WHERE node_id = ?1",
            rusqlite::params![node_id],
            |r| r.get(0),
        )
        .unwrap_or_else(|e| panic!("missing node {node_id}: {e}"));
    serde_json::from_str(&raw).expect("valid meta json")
}

fn has_edge(store: &Store, dst_id: &str, rel: EdgeRelation, src_file: &str) -> bool {
    store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM edges e JOIN nodes n ON n.node_id = e.src_id
             WHERE e.dst_id = ?1 AND e.relation = ?2 AND n.file = ?3",
            rusqlite::params![dst_id, rel, src_file],
            |r| r.get::<_, i64>(0),
        )
        .expect("query edge")
        > 0
}

#[test]
fn test_nextjs_route_groups_server_actions_prisma_drizzle_zod_and_tanstack_query() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "package.json",
        r#"{"name":"next-shop","dependencies":{"next":"15.0.0","react":"19.0.0","@tanstack/react-query":"5.0.0","zod":"3.23.0","drizzle-orm":"0.36.0"}}"#,
    );
    write_file(
        repo,
        "app/(shop)/api/orders/[id]/route.ts",
        r#"export async function POST(req: Request) {
  return new Response(JSON.stringify({ ok: true }));
}
"#,
    );
    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';

export async function submitOrder(orderId: string) {
  return { ok: true, orderId };
}
"#,
    );
    write_file(
        repo,
        "app/OrderForm.tsx",
        r#"'use client';
import { submitOrder } from './actions/order';

export function OrderForm() {
  async function handleSubmit() {
    await fetch('/api/orders/42', { method: 'POST' });
    await submitOrder('42');
  }
  return <form onSubmit={handleSubmit}><button type="submit">Pay</button></form>;
}
"#,
    );
    write_file(
        repo,
        "prisma/schema.prisma",
        r#"model TradeOrder {
  id          BigInt @id
  amountCents Int    @map("amount_cents")

  @@map("trade_order")
}
"#,
    );
    write_file(
        repo,
        "db/schema.ts",
        r#"import { pgTable, serial, integer } from 'drizzle-orm/pg-core';
import { z } from 'zod';

export const invoices = pgTable('invoices', {
  id: serial('id').primaryKey(),
  total: integer('total').notNull(),
});

export const InvoiceSchema = z.object({
  id: z.number(),
  total: z.number(),
});
"#,
    );
    write_file(
        repo,
        "hooks/useOrders.ts",
        r#"import { useQuery } from '@tanstack/react-query';

export function useOrders(id: string) {
  return useQuery({
    queryKey: ['orders', id],
    queryFn: () => fetch(`/api/orders/${id}`).then((r) => r.json()),
  });
}
"#,
    );
    write_file(
        repo,
        "hooks/useCancelOrder.ts",
        r#"import { useMutation, useQueryClient } from '@tanstack/react-query';

export function useCancelOrder() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => fetch(`/api/orders/${id}`, { method: 'POST' }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['orders'] });
    },
  });
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("baseline index");

    // 1. Next.js route group & dynamic [id] segment normalized to api:POST:/api/orders/{}.
    assert!(
        node_exists(&store, "api:POST:/api/orders/{}", NodeKind::Endpoint),
        "expected api:POST:/api/orders/{{}} endpoint node"
    );
    let all_chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("baseline check --all");
    assert!(
        !all_chk
            .findings
            .iter()
            .any(|f| { f.code == "FE_ORPHAN_API" && f.target_file == "app/OrderForm.tsx" }),
        "fetch('/api/orders/42', POST) must match app/(shop)/api/orders/[id]/route.ts, got {:?}",
        all_chk.findings
    );

    // 2. Drizzle table & Zod DTO schema.
    assert!(
        node_exists(&store, "table:invoices", NodeKind::Table),
        "expected table:invoices from Drizzle pgTable"
    );
    let inv_meta = node_meta(&store, "table:invoices");
    assert_eq!(inv_meta["columns"], serde_json::json!(["id", "total"]));
    assert!(
        node_exists(&store, "type:fe:InvoiceSchema", NodeKind::TypeContract),
        "expected type:fe:InvoiceSchema from Zod z.object"
    );
    let zod_meta = node_meta(&store, "type:fe:InvoiceSchema");
    assert_eq!(zod_meta["fields"], serde_json::json!(["id", "total"]));

    // 3. Prisma model node metadata.
    assert!(
        node_exists(&store, "type:TradeOrder", NodeKind::TypeContract),
        "expected type:TradeOrder entity from schema.prisma"
    );
    let role: NodeRole = store
        .conn()
        .query_row(
            "SELECT role FROM nodes WHERE node_id = 'type:TradeOrder'",
            [],
            |r| r.get(0),
        )
        .expect("query role");
    assert_eq!(role, NodeRole::Entity);
    let p_meta = node_meta(&store, "type:TradeOrder");
    assert_eq!(
        p_meta["db_columns"],
        serde_json::json!(["id", "amount_cents"])
    );

    // 4. TanStack Query cache channel edges.
    assert!(
        has_edge(
            &store,
            "cache:orders",
            EdgeRelation::ReadsCache,
            "hooks/useOrders.ts"
        ),
        "useQuery should emit ReadsCache -> cache:orders"
    );
    assert!(
        has_edge(
            &store,
            "cache:orders",
            EdgeRelation::EvictsCache,
            "hooks/useCancelOrder.ts"
        ),
        "invalidateQueries should emit EvictsCache -> cache:orders"
    );

    // 5. Mutate: rename server action, add SQL migration column, edit cache writer body.
    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';

export async function submitOrderV2(orderId: string) {
  return { ok: true, orderId };
}
"#,
    );
    write_file(
        repo,
        "db/migration/V2__add_risk_flag.sql",
        "ALTER TABLE trade_order ADD COLUMN risk_flag VARCHAR(16);\n",
    );
    write_file(
        repo,
        "hooks/useCancelOrder.ts",
        r#"import { useMutation, useQueryClient } from '@tanstack/react-query';

export function useCancelOrder() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      fetch(`/api/orders/${id}`, { method: 'POST', body: JSON.stringify({ cancel: true }) }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['orders'] });
    },
  });
}
"#,
    );

    let store2 = index_workspace(repo, &[]).expect("mutated index");
    let chk = run_check(repo, &store2, &CheckOptions::default()).expect("mutated check");

    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "SERVER_ACTION_BROKEN"
                && f.target_file == "app/OrderForm.tsx"
        }),
        "expected HIGH SERVER_ACTION_BROKEN on app/OrderForm.tsx, got {:?}",
        chk.findings
    );
    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "DDL_COLUMN_UNSYNCED"
                && f.target_file == "prisma/schema.prisma"
        }),
        "expected HIGH DDL_COLUMN_UNSYNCED on prisma/schema.prisma, got {:?}",
        chk.findings
    );
    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "CACHE_CHANNEL_UNTOUCHED"
                && f.target_file == "hooks/useOrders.ts"
        }),
        "expected MEDIUM CACHE_CHANNEL_UNTOUCHED on hooks/useOrders.ts, got {:?}",
        chk.findings
    );
}

#[test]
fn test_nextjs_src_app_catch_all_inline_use_server_and_helpers() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "package.json",
        r#"{"name":"next-edge","dependencies":{"next":"15.0.0","react":"19.0.0"}}"#,
    );
    write_file(
        repo,
        "src/app/(marketing)/api/files/[...slug]/route.ts",
        r#"export const GET = async () => new Response('ok');
async function handleDelete() { return new Response('deleted'); }
export { handleDelete as DELETE };
"#,
    );
    write_file(
        repo,
        "app/api/docs/[[...slug]]/route.ts",
        "export async function PATCH() { return new Response('patched'); }\n",
    );
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export type OrderInput = { id: string };

export function formatOrderId(id: string) {
  return `ORD-${id}`;
}

export async function approveOrder(id: string) {
  'use server';
  return { approved: true, id };
}
"#,
    );
    write_file(
        repo,
        "src/app/AdminPanel.tsx",
        r#"'use client';
import { approveOrder, formatOrderId, type OrderInput } from './actions/mixed';

export function AdminPanel({ input }: { input: OrderInput }) {
  const label = formatOrderId(input.id);
  async function go() {
    await fetch('/api/files/2026/report.pdf', { method: 'GET' });
    await fetch('/api/files/2026/report.pdf', { method: 'DELETE' });
    await fetch('/api/docs', { method: 'PATCH' });
    await fetch('/api/docs/getting-started/intro', { method: 'PATCH' });
    await approveOrder(label);
  }
  return <button onClick={go}>{label}</button>;
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    assert!(node_exists(
        &store,
        "api:GET:/api/files/{}",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "api:DELETE:/api/files/{}",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "api:PATCH:/api/docs/{}",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "server_action:src/app/actions/mixed.ts:approveOrder",
        NodeKind::ServerAction
    ));
    assert!(
        !node_exists(
            &store,
            "server_action:src/app/actions/mixed.ts:formatOrderId",
            NodeKind::ServerAction
        ),
        "non-action exported helper must NOT emit ServerAction node"
    );

    let baseline_chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check all");
    assert!(
        !baseline_chk
            .findings
            .iter()
            .any(|f| f.code == "FE_ORPHAN_API"),
        "catch-all and optional catch-all routes should match: {:?}",
        baseline_chk.findings
    );
    assert!(
        !baseline_chk
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "no broken server action expected on clean baseline: {:?}",
        baseline_chk.findings
    );

    // Renaming non-action helper only must NOT trigger SERVER_ACTION_BROKEN.
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export type OrderInput = { id: string };

export function formatOrderLabel(id: string) {
  return `ORD-${id}`;
}

export async function approveOrder(id: string) {
  'use server';
  return { approved: true, id };
}
"#,
    );
    let st_helper = index_workspace(repo, &[]).expect("reindex helper rename");
    let chk_helper = run_check(repo, &st_helper, &CheckOptions::default()).expect("check helper");
    assert!(
        !chk_helper
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "renaming non-action helper must NOT trigger SERVER_ACTION_BROKEN: {:?}",
        chk_helper.findings
    );

    // Renaming inline 'use server' action MUST trigger HIGH SERVER_ACTION_BROKEN.
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export type OrderInput = { id: string };

export function formatOrderId(id: string) {
  return `ORD-${id}`;
}

export async function approveOrderV2(id: string) {
  'use server';
  return { approved: true, id };
}
"#,
    );
    let st_act = index_workspace(repo, &[]).expect("reindex action rename");
    let chk_act = run_check(repo, &st_act, &CheckOptions::default()).expect("check action");
    assert!(
        chk_act
            .findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "expected HIGH SERVER_ACTION_BROKEN for renamed inline 'use server' action: {:?}",
        chk_act.findings
    );

    // Updating client component clears SERVER_ACTION_BROKEN.
    write_file(
        repo,
        "src/app/AdminPanel.tsx",
        r#"'use client';
import { approveOrderV2, formatOrderId, type OrderInput } from './actions/mixed';

export function AdminPanel({ input }: { input: OrderInput }) {
  return <button onClick={() => approveOrderV2(formatOrderId(input.id))}>OK</button>;
}
"#,
    );
    let st_fixed = index_workspace(repo, &[]).expect("reindex fixed");
    let chk_fixed = run_check(repo, &st_fixed, &CheckOptions::default()).expect("check fixed");
    assert!(
        !chk_fixed
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "expected SERVER_ACTION_BROKEN cleared after updating client: {:?}",
        chk_fixed.findings
    );
}

#[test]
fn test_nextjs_barrel_reexport_and_type_import_no_false_positive() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "package.json",
        r#"{"name":"next-barrel","dependencies":{"next":"15.0.0","react":"19.0.0"}}"#,
    );
    write_file(
        repo,
        "app/actions/pay.ts",
        r#"'use server';
export interface PayInput { id: string; }
export async function payOrder(input: PayInput) { return { ok: true, id: input.id }; }
"#,
    );
    write_file(repo, "app/actions/index.ts", "export * from './pay';\n");
    write_file(
        repo,
        "app/PayButton.tsx",
        r#"'use client';
import { payOrder, PayInput } from './actions';

export function PayButton({ data }: { data: PayInput }) {
  return <form action={payOrder.bind(null, data)}><button>Pay</button></form>;
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert!(
        !chk.findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "barrel re-export & value-syntax interface import must not false-flag: {:?}",
        chk.findings
    );
    assert!(
        has_edge(
            &store,
            "server_action:app/actions/pay.ts:payOrder",
            EdgeRelation::CallsServerAction,
            "app/PayButton.tsx"
        ),
        "expected CallsServerAction through barrel re-export"
    );

    // Cold broken reference to a renamed action inside a file-level 'use server' module.
    write_file(
        repo,
        "app/actions/pay.ts",
        r#"'use server';
export interface PayInput { id: string; }
export async function payOrderV2(input: PayInput) { return { ok: true, id: input.id }; }
"#,
    );
    let st2 = index_workspace(repo, &[]).expect("reindex");
    let chk2 = run_check(repo, &st2, &CheckOptions::default()).expect("check2");
    assert!(
        chk2.findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "expected HIGH SERVER_ACTION_BROKEN through barrel re-export: {:?}",
        chk2.findings
    );
}

#[test]
fn test_swr_cache_channels_prisma_relations_and_drizzle_sql_precedence() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "prisma/schema.prisma",
        r#"model User {
  id BigInt @id
  orders TradeOrder[]
}

model TradeOrder {
  id          BigInt @id
  amountCents Int    @map("amount_cents")
  buyer       User   @relation(fields: [buyerId], references: [id])
  buyerId     BigInt @map("buyer_id")

  @@map("trade_order")
}
"#,
    );
    write_file(
        repo,
        "db/migration/V1__invoices.sql",
        "CREATE TABLE invoices (id INT PRIMARY KEY, total INT NOT NULL, tax INT);\n",
    );
    write_file(
        repo,
        "db/drizzle.ts",
        r#"import { mysqlTable, sqliteTable, int, text } from 'drizzle-orm/mysql-core';
import { z } from 'zod';

export const invoices = mysqlTable('invoices', (t) => ({
  id: t.int('id').primaryKey(),
  total: t.int('total').notNull(),
}));

export const sessions = sqliteTable('sessions', {
  sid: text('sid').primaryKey(),
  userId: int('user_id').notNull(),
});

export const BaseItem = z.object({ id: z.string(), secret: z.string() });
export const PublicItem = BaseItem.omit({ secret: true }).extend({ title: z.string() });
"#,
    );
    write_file(
        repo,
        "hooks/useProfile.ts",
        r#"import useSWR from 'swr';

export function useProfile() {
  return useSWR('/api/profile', (url: string) => fetch(url).then((r) => r.json()));
}
"#,
    );
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 1;
  }
  async function save(name: string) {
    mutation.mutate(name);
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    write_file(
        repo,
        "hooks/useUnrelated.ts",
        "export function helper(a: number) { return a * 2; }\n",
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");

    // Prisma relation fields excluded from db_columns.
    let p_meta = node_meta(&store, "type:TradeOrder");
    assert_eq!(
        p_meta["db_columns"],
        serde_json::json!(["id", "amount_cents", "buyer_id"])
    );

    // SQL DDL Exact table wins over Drizzle Inferred table.
    let inv_meta = node_meta(&store, "table:invoices");
    assert_eq!(
        inv_meta["columns"],
        serde_json::json!(["id", "tax", "total"]),
        "SQL DDL must remain authoritative over Drizzle table:invoices"
    );
    assert!(node_exists(&store, "table:sessions", NodeKind::Table));
    let ses_meta = node_meta(&store, "table:sessions");
    assert_eq!(ses_meta["columns"], serde_json::json!(["sid", "user_id"]));
    let pub_meta = node_meta(&store, "type:fe:PublicItem");
    assert_eq!(pub_meta["fields"], serde_json::json!(["id", "title"]));

    // SWR reads/evicts link via cache:/api/profile; TanStack mutation.mutate() does NOT emit cache edge.
    assert!(has_edge(
        &store,
        "cache:/api/profile",
        EdgeRelation::ReadsCache,
        "hooks/useProfile.ts"
    ));
    assert!(has_edge(
        &store,
        "cache:/api/profile",
        EdgeRelation::EvictsCache,
        "hooks/useUpdateProfile.ts"
    ));
    let bogus_cache: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM edges WHERE relation IN ('READS_CACHE', 'EVICTS_CACHE') AND dst_id != 'cache:/api/profile'",
            [],
            |r| r.get(0),
        )
        .expect("query bogus cache edges");
    assert_eq!(
        bogus_cache, 0,
        "mutation.mutate() must not emit cache edges"
    );

    // Editing comment only in writer file must stay silent.
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  // benign comment edit
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 1;
  }
  async function save(name: string) {
    mutation.mutate(name);
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    let st_comment = index_workspace(repo, &[]).expect("reindex comment");
    let chk_comment =
        run_check(repo, &st_comment, &CheckOptions::default()).expect("check comment");
    assert!(
        !chk_comment
            .findings
            .iter()
            .any(|f| f.code == "CACHE_CHANNEL_UNTOUCHED"),
        "comment-only edit must not fire CACHE_CHANNEL_UNTOUCHED: {:?}",
        chk_comment.findings
    );

    // Editing unrelatedHelper() in the writer file must NOT fire CACHE_CHANNEL_UNTOUCHED.
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 2;
  }
  async function save(name: string) {
    mutation.mutate(name);
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    let st_unrel = index_workspace(repo, &[]).expect("reindex unrelated");
    let chk_unrel = run_check(repo, &st_unrel, &CheckOptions::default()).expect("check unrelated");
    assert!(
        !chk_unrel
            .findings
            .iter()
            .any(|f| f.code == "CACHE_CHANNEL_UNTOUCHED"),
        "editing unrelatedHelper must not fire CACHE_CHANNEL_UNTOUCHED: {:?}",
        chk_unrel.findings
    );

    // Editing body of save() emits MEDIUM CACHE_CHANNEL_UNTOUCHED on hooks/useProfile.ts.
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 1;
  }
  async function save(name: string) {
    mutation.mutate(name.trim());
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    let st_body = index_workspace(repo, &[]).expect("reindex body");
    let chk_body = run_check(repo, &st_body, &CheckOptions::default()).expect("check body");
    assert!(
        chk_body.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "CACHE_CHANNEL_UNTOUCHED"
                && f.target_file == "hooks/useProfile.ts"
        }),
        "expected MEDIUM CACHE_CHANNEL_UNTOUCHED on hooks/useProfile.ts: {:?}",
        chk_body.findings
    );

    // Editing Drizzle file must NOT overwrite SQL DDL's table:invoices.
    write_file(
        repo,
        "db/drizzle.ts",
        r#"import { mysqlTable, sqliteTable, int, text } from 'drizzle-orm/mysql-core';
import { z } from 'zod';

export const invoices = mysqlTable('invoices', (t) => ({
  id: t.int('id').primaryKey(),
  total: t.int('total').notNull(),
  note: t.text('note'),
}));

export const sessions = sqliteTable('sessions', {
  sid: text('sid').primaryKey(),
  userId: int('user_id').notNull(),
});

export const BaseItem = z.object({ id: z.string(), secret: z.string() });
export const PublicItem = BaseItem.omit({ secret: true }).extend({ title: z.string() });
"#,
    );
    let st_drz = index_workspace(repo, &[]).expect("reindex drizzle");
    let inv_after = node_meta(&st_drz, "table:invoices");
    assert_eq!(
        inv_after["columns"],
        serde_json::json!(["id", "tax", "total"]),
        "editing Drizzle must not overwrite SQL DDL Exact table:invoices"
    );
}

#[test]
fn test_fix_r1_type_exports_non_actions_and_multi_star_barrel_ns_imports() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';
type LocalNote = { text: string };
export { LocalNote };
export const ACTIONS_VERSION = 'v1';
export function syncLabel(x: string) { return x.trim(); }
export async function submitOrder(id: string) { return { ok: true, id }; }
"#,
    );
    write_file(
        repo,
        "app/actions/pay.ts",
        r#"'use server';
export interface PayInput { id: string; }
export async function payOrder(input: PayInput) { return { ok: true, id: input.id }; }
"#,
    );
    write_file(
        repo,
        "app/actions/index.ts",
        "export * from './order';\nexport * from './pay';\n",
    );
    write_file(
        repo,
        "app/actions/helpers.ts",
        "export function helperLabel(s: string) { return s; }\n",
    );
    write_file(
        repo,
        "app/actions/mixed_barrel.ts",
        "export * from './order';\nexport * from './helpers';\n",
    );
    write_file(
        repo,
        "app/Consumer.tsx",
        r#"'use client';
import { PayInput } from './actions/pay';
import { ACTIONS_VERSION, syncLabel } from './actions/order';
import * as actions from './actions';
import * as mixed from './actions/mixed_barrel';

export function Consumer({ p }: { p: PayInput }) {
  const v = `${ACTIONS_VERSION}:${syncLabel(p.id)}`;
  async function run() {
    await actions.payOrder(p);
    await actions.submitOrder(v);
    await mixed.submitOrder(v);
  }
  return <button onClick={run}>{v}</button>;
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");

    // Finding 1: non-action exports and local types must NOT emit ServerAction nodes.
    assert!(node_exists(
        &store,
        "server_action:app/actions/order.ts:submitOrder",
        NodeKind::ServerAction
    ));
    assert!(!node_exists(
        &store,
        "server_action:app/actions/order.ts:LocalNote",
        NodeKind::ServerAction
    ));
    assert!(!node_exists(
        &store,
        "server_action:app/actions/order.ts:ACTIONS_VERSION",
        NodeKind::ServerAction
    ));
    assert!(!node_exists(
        &store,
        "server_action:app/actions/order.ts:syncLabel",
        NodeKind::ServerAction
    ));

    // Finding 2: namespace import through multi-`export *` barrel resolves concrete targets.
    assert!(has_edge(
        &store,
        "server_action:app/actions/pay.ts:payOrder",
        EdgeRelation::CallsServerAction,
        "app/Consumer.tsx"
    ));
    assert!(has_edge(
        &store,
        "server_action:app/actions/order.ts:submitOrder",
        EdgeRelation::CallsServerAction,
        "app/Consumer.tsx"
    ));

    // Finding 1: renaming/removing PayInput (value-syntax type import) must NOT false-block.
    write_file(
        repo,
        "app/actions/pay.ts",
        r#"'use server';
export interface PayInputV2 { id: string; }
export async function payOrder(input: PayInputV2) { return { ok: true, id: input.id }; }
"#,
    );
    write_file(
        repo,
        "app/Consumer.tsx",
        r#"'use client';
import { PayInput } from './actions/pay';
import * as actions from './actions';

export function Consumer({ p }: { p: PayInput }) {
  return <button onClick={() => actions.payOrder(p)}>Pay</button>;
}
"#,
    );
    let st_type = index_workspace(repo, &[]).expect("reindex type rename");
    let chk_type = run_check(repo, &st_type, &CheckOptions::default()).expect("check type rename");
    assert!(
        !chk_type
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "renamed value-syntax type import must NOT trigger SERVER_ACTION_BROKEN: {:?}",
        chk_type.findings
    );

    // Finding 2: multi-`export *` barrel cold index detects renamed action across `'use server'` modules.
    let ws2 = tempfile::tempdir().expect("tempdir2");
    let repo2 = ws2.path();
    write_file(
        repo2,
        "app/actions/order.ts",
        "'use server';\nexport async function submitOrderV2(id: string) { return id; }\n",
    );
    write_file(
        repo2,
        "app/actions/pay.ts",
        "'use server';\nexport async function payOrder(id: string) { return id; }\n",
    );
    write_file(
        repo2,
        "app/actions/index.ts",
        "export * from './order';\nexport * from './pay';\n",
    );
    write_file(
        repo2,
        "app/Client.tsx",
        "'use client';\nimport * as actions from './actions';\nexport const go = () => actions.submitOrder('1');\n",
    );
    let st_cold = index_workspace(repo2, &[]).expect("cold index");
    let chk_cold = run_check(
        repo2,
        &st_cold,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("cold check");
    assert!(
        chk_cold
            .findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "cold index through multi-star `'use server'` barrel must catch broken action: {:?}",
        chk_cold.findings
    );

    // Mixed barrel: renaming plain helper in non-'use server' file must NOT false-block.
    let ws3 = tempfile::tempdir().expect("tempdir3");
    let repo3 = ws3.path();
    write_file(
        repo3,
        "app/actions/order.ts",
        "'use server';\nexport async function submitOrder(id: string) { return id; }\n",
    );
    write_file(
        repo3,
        "app/actions/helpers.ts",
        "export function helperLabelV2(s: string) { return s; }\n",
    );
    write_file(
        repo3,
        "app/actions/mixed.ts",
        "export * from './order';\nexport * from './helpers';\n",
    );
    write_file(
        repo3,
        "app/Client.tsx",
        "'use client';\nimport * as actions from './actions/mixed';\nexport const lbl = () => actions.helperLabel('a');\n",
    );
    let st_mix = index_workspace(repo3, &[]).expect("mixed index");
    let chk_mix = run_check(
        repo3,
        &st_mix,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("mixed check");
    assert!(
        !chk_mix
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "renamed plain helper in mixed barrel must NOT false-block: {:?}",
        chk_mix.findings
    );
}

#[test]
fn test_fix_r1_inline_coedit_cold_form_prisma_app_paths_ast_and_zod_flags() {
    // Findings 3, 4, 5, 6, 7.
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    // Finding 3: co-edited inline 'use server' rename + cold JSX form action={...}
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export function plainHelper(x: string) { return x; }
export async function approveOrder(id: string) {
  'use server';
  return { ok: true, id };
}
"#,
    );
    write_file(
        repo,
        "src/app/AdminPanel.tsx",
        r#"'use client';
import { approveOrder, plainHelper } from './actions/mixed';
export function AdminPanel() {
  return <button onClick={() => approveOrder(plainHelper('1'))}>Go</button>;
}
"#,
    );
    // Finding 4: Prisma line-comment with odd quote + single-line model before next model
    write_file(
        repo,
        "prisma/schema.prisma",
        r#"// user's "primary key note
model User { id Int @id }
model TradeOrder {
  id BigInt @id
  amountCents Int @map("amount_cents")
  @@map("trade_order")
}
"#,
    );
    // Finding 5: subpaths containing `app`
    write_file(
        repo,
        "src/app/v1/app/health/route.ts",
        "export async function GET() { return new Response('ok'); }\n",
    );
    write_file(
        repo,
        "apps/web/src/app/v1/app/ping/route.ts",
        "export async function GET() { return new Response('pong'); }\n",
    );
    write_file(
        repo,
        "app/v1/app/ready/route.ts",
        "export async function GET() { return new Response('ready'); }\n",
    );
    // Finding 6: ActionRefWalker & OrmQueryWalker AST edge kinds
    write_file(
        repo,
        "app/actions/extra.ts",
        r#"'use server';
export async function assignAct() { return 1; }
export async function newAct() { return 2; }
export async function spreadAct() { return 3; }
export async function jsxSpreadAct() { return 4; }
export async function chainAct() { return 5; }
"#,
    );
    write_file(
        repo,
        "app/ExtraRefs.tsx",
        r#"'use client';
import { assignAct, newAct, spreadAct, jsxSpreadAct } from './actions/extra';
import * as extraNs from './actions/extra';

class Runner { constructor(..._args: unknown[]) {} }
export function ExtraRefs() {
  let holder: unknown;
  holder = assignAct;
  const r = new Runner(newAct);
  const run = (...xs: unknown[]) => xs.length;
  run(...[spreadAct], holder, r);
  extraNs?.chainAct();
  return <form {...{ action: jsxSpreadAct }} />;
}
"#,
    );
    write_file(
        repo,
        "hooks/ExtraCache.tsx",
        r#"import { QueryClient } from '@tanstack/react-query';
export class CacheBox {
  init = (qc: QueryClient) => {
    let f: unknown;
    f = qc.invalidateQueries({ queryKey: ['assign_k'] });
    return new Object(...[qc.invalidateQueries({ queryKey: ['spread_k'] })], f);
  };
  static {
    new QueryClient().invalidateQueries({ queryKey: ['static_k'] });
  }
}
export function CacheView({ qc }: { qc: QueryClient }) {
  return <div {...{ ref: () => qc.invalidateQueries({ queryKey: ['jsx_k'] }) }} />;
}
"#,
    );
    // Finding 7: Zod omit/pick boolean values
    write_file(
        repo,
        "db/zod_flags.ts",
        r#"import { z } from 'zod';
export const Base = z.object({ id: z.string(), secret: z.string(), internal: z.boolean() });
export const Omitted = Base.omit({ secret: false, internal: true });
export const Picked = Base.pick({ id: true, secret: false });
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");

    // Finding 4 assertions
    assert!(node_exists(&store, "type:User", NodeKind::TypeContract));
    assert_eq!(
        node_meta(&store, "type:User")["db_columns"],
        serde_json::json!(["id"])
    );
    assert!(node_exists(
        &store,
        "type:TradeOrder",
        NodeKind::TypeContract
    ));
    assert_eq!(
        node_meta(&store, "type:TradeOrder")["db_columns"],
        serde_json::json!(["id", "amount_cents"])
    );
    assert_eq!(
        node_meta(&store, "type:TradeOrder")["table_name"],
        serde_json::json!("trade_order")
    );

    // Finding 5 assertions
    assert!(node_exists(
        &store,
        "api:GET:/v1/app/health",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "api:GET:/v1/app/ping",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "api:GET:/v1/app/ready",
        NodeKind::Endpoint
    ));
    assert!(!node_exists(&store, "api:GET:/health", NodeKind::Endpoint));

    // Finding 6 assertions
    for act in [
        "assignAct",
        "newAct",
        "spreadAct",
        "jsxSpreadAct",
        "chainAct",
    ] {
        assert!(
            has_edge(
                &store,
                &format!("server_action:app/actions/extra.ts:{act}"),
                EdgeRelation::CallsServerAction,
                "app/ExtraRefs.tsx"
            ),
            "expected CallsServerAction for {act}"
        );
    }
    for ck in ["assign_k", "spread_k", "static_k", "jsx_k"] {
        assert!(
            has_edge(
                &store,
                &format!("cache:{ck}"),
                EdgeRelation::EvictsCache,
                "hooks/ExtraCache.tsx"
            ),
            "expected EvictsCache for cache:{ck}"
        );
    }

    // Finding 7 assertions
    assert_eq!(
        node_meta(&store, "type:fe:Omitted")["fields"],
        serde_json::json!(["id", "secret"])
    );
    assert_eq!(
        node_meta(&store, "type:fe:Picked")["fields"],
        serde_json::json!(["id"])
    );

    // Finding 3a: co-edit inline action rename + client edit still flags HIGH SERVER_ACTION_BROKEN
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export function plainHelper(x: string) { return x; }
export async function approveOrderV2(id: string) {
  'use server';
  return { ok: true, id };
}
"#,
    );
    write_file(
        repo,
        "src/app/AdminPanel.tsx",
        r#"'use client';
import { approveOrder, plainHelper } from './actions/mixed';
export function AdminPanel() {
  // co-edited UI label without fixing approveOrder
  return <button onClick={() => approveOrder(plainHelper('1'))}>Submit</button>;
}
"#,
    );
    let st_coedit = index_workspace(repo, &[]).expect("coedit reindex");
    let chk_coedit = run_check(repo, &st_coedit, &CheckOptions::default()).expect("coedit check");
    assert!(
        chk_coedit
            .findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "co-edited inline action rename must flag HIGH SERVER_ACTION_BROKEN: {:?}",
        chk_coedit.findings
    );

    // Finding 3b: cold index with JSX `<form action={missingInline}>` in mixed module
    let ws2 = tempfile::tempdir().expect("tempdir2");
    let repo2 = ws2.path();
    write_file(
        repo2,
        "src/app/actions/mixed.ts",
        r#"export async function currentInline() { 'use server'; return 1; }
"#,
    );
    write_file(
        repo2,
        "src/app/Form.tsx",
        r#"'use client';
import { missingInline } from './actions/mixed';
export function Form() { return <form action={missingInline}><button>Go</button></form>; }
"#,
    );
    let st_form = index_workspace(repo2, &[]).expect("cold form index");
    let chk_form = run_check(
        repo2,
        &st_form,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("cold form check");
    assert!(
        chk_form
            .findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "cold JSX form action={{missingInline}} must flag HIGH SERVER_ACTION_BROKEN: {:?}",
        chk_form.findings
    );
}

#[test]
fn test_fix_r2_nested_multi_star_barrel_all_use_server_vs_mixed_intermediate() {
    // 2-level pure intermediate barrel -> all leaf targets are file-level `'use server'`.
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "app/actions/sub/order.ts",
        "'use server';\nexport async function submitOrderV2(id: string) { return id; }\n",
    );
    write_file(
        repo,
        "app/actions/sub/refund.ts",
        "'use server';\nexport async function refundOrder(id: string) { return id; }\n",
    );
    write_file(
        repo,
        "app/actions/sub/index.ts",
        "export * from './order';\nexport * from './refund';\n",
    );
    write_file(
        repo,
        "app/actions/pay.ts",
        "'use server';\nexport async function payOrder(id: string) { return id; }\n",
    );
    write_file(
        repo,
        "app/actions/index.ts",
        "export * from './sub';\nexport * from './pay';\n",
    );
    write_file(
        repo,
        "app/Client.tsx",
        "'use client';\nimport * as actions from './actions';\nexport const go = () => actions.submitOrder('1');\n",
    );
    let store = index_workspace(repo, &[]).expect("cold nested index");
    let chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("cold nested check");
    assert!(
        chk.findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "cold index through nested pure `'use server'` star barrels must flag HIGH SERVER_ACTION_BROKEN: {:?}",
        chk.findings
    );

    // Control: intermediate barrel with its own non-`'use server'` export must NOT false-block.
    let ws2 = tempfile::tempdir().expect("tempdir2");
    let repo2 = ws2.path();
    write_file(
        repo2,
        "app/actions/sub/order.ts",
        "'use server';\nexport async function submitOrder(id: string) { return id; }\n",
    );
    write_file(
        repo2,
        "app/actions/sub/index.ts",
        "export * from './order';\nexport function helperV2() { return 1; }\n",
    );
    write_file(repo2, "app/actions/index.ts", "export * from './sub';\n");
    write_file(
        repo2,
        "app/Client.tsx",
        "'use client';\nimport * as actions from './actions';\nexport const h = () => actions.helper();\n",
    );
    let store2 = index_workspace(repo2, &[]).expect("mixed nested index");
    let chk2 = run_check(
        repo2,
        &store2,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("mixed nested check");
    assert!(
        !chk2
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "nested barrel with own non-'use server' export must NOT false-block: {:?}",
        chk2.findings
    );
}

#[test]
fn test_final_fix_destructured_and_export_all_as_in_use_server() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "app/actions/sub.ts",
        "export async function run(id: string) { return { id }; }\nexport type SubCfg = { id: string };\n",
    );
    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';
const fallback = () => 'fb';
const buildActions = () => ({
  createOrder: (id: string) => id,
  nested: { deleteOrder: (id: string) => id },
  extra: 1,
});
const list = [(id: string) => id, 'unused', (id: string) => id, 'tail'];

export const { createOrder, nested: { deleteOrder: del = fallback }, ...restActions } = buildActions();
export const [firstAction, , thirdAction = fallback, ...moreActions] = list;
export * as sub from './sub';
export type * as subTypes from './sub';

export async function realAction(id: string) {
  return { ok: true, id };
}
"#,
    );
    write_file(
        repo,
        "app/Consumer.tsx",
        r#"'use client';
import {
  createOrder,
  del,
  restActions,
  firstAction,
  thirdAction,
  moreActions,
  sub,
  subTypes,
  realAction,
} from './actions/order';
import * as actions from './actions/order';

export function Consumer({ cfg }: { cfg: subTypes.SubCfg }) {
  async function handle() {
    createOrder(cfg.id);
    del(cfg.id);
    firstAction(cfg.id);
    thirdAction(cfg.id);
    await sub.run(cfg.id);
    await actions.createOrder(cfg.id);
    await actions.sub.run(cfg.id);
    await realAction(cfg.id);
    return [restActions, moreActions];
  }
  return <button onClick={handle}>Go</button>;
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    assert!(node_exists(
        &store,
        "server_action:app/actions/order.ts:realAction",
        NodeKind::ServerAction
    ));
    let chk_all = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check --all");
    assert_eq!(
        chk_all.high_count, 0,
        "destructured and export * as exports in file-level 'use server' must produce 0 HIGH findings, got {:?}",
        chk_all.findings
    );

    // Ensure a real missing Server Action in the same module still triggers HIGH.
    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';
const fallback = () => 'fb';
const buildActions = () => ({
  createOrder: (id: string) => id,
  nested: { deleteOrder: (id: string) => id },
  extra: 1,
});
const list = [(id: string) => id, 'unused', (id: string) => id, 'tail'];

export const { createOrder, nested: { deleteOrder: del = fallback }, ...restActions } = buildActions();
export const [firstAction, , thirdAction = fallback, ...moreActions] = list;
export * as sub from './sub';
export type * as subTypes from './sub';

export async function realActionV2(id: string) {
  return { ok: true, id };
}
"#,
    );
    let st2 = index_workspace(repo, &[]).expect("reindex");
    let chk2 = run_check(repo, &st2, &CheckOptions::default()).expect("check mutated");
    assert!(
        chk2.findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "renaming realAction must still flag HIGH SERVER_ACTION_BROKEN: {:?}",
        chk2.findings
    );
    assert!(
        chk2.findings
            .iter()
            .filter(|f| f.code == "SERVER_ACTION_BROKEN")
            .all(|f| f.message.contains("realAction")),
        "only realAction should be flagged as broken, got {:?}",
        chk2.findings
    );
}
