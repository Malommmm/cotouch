use std::fmt;
use std::str::FromStr;

use rusqlite::types::{Assign, FromSql, FromSqlError, FromSqlResult, ValueRef};
use rusqlite::ToSql;
use serde::{Deserialize, Serialize};

macro_rules! sql_enum {
    (
        $(#[$meta:meta])*
        pub enum $name:ident {
            $(
                $variant:ident => $str_val:literal
            ),+ $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
        pub enum $name {
            $(
                #[serde(rename = $str_val)]
                $variant,
            )+
        }

        impl $name {
            pub const ALL: &'static [Self] = &[
                $(Self::$variant,)+
            ];

            pub fn as_str(&self) -> &'static str {
                match self {
                    $(Self::$variant => $str_val,)+
                }
            }

            pub fn parse(s: &str) -> Option<Self> {
                match s {
                    $($str_val => Some(Self::$variant),)+
                    _ => None,
                }
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(self.as_str())
            }
        }

        impl FromStr for $name {
            type Err = String;

            fn from_str(s: &str) -> std::result::Result<Self, Self::Err> {
                Self::parse(s).ok_or_else(|| {
                    format!("invalid {} literal: '{s}'", stringify!($name))
                })
            }
        }

        impl ToSql for $name {
            fn to_sql(&self, assign: Assign<'_>) -> rusqlite::Result<()> {
                self.as_str().to_sql(assign)
            }
        }

        impl FromSql for $name {
            fn column_result(value: ValueRef<'_>) -> FromSqlResult<Self> {
                let s = value.as_str()?;
                Self::parse(s).ok_or_else(|| {
                    FromSqlError::Other(Box::new(std::io::Error::new(
                        std::io::ErrorKind::InvalidData,
                        format!("invalid {} value in SQLite: '{s}'", stringify!($name)),
                    )))
                })
            }
        }
    };
}

sql_enum! {
    pub enum NodeKind {
        File => "file",
        Endpoint => "endpoint",
        TauriCmd => "tauri_cmd",
        ServerAction => "server_action",
        FeCall => "fe_call",
        TypeContract => "type_contract",
        EnumType => "enum_type",
        MapperXml => "mapper_xml",
        GatewayConfig => "gateway_config",
        Table => "table",
        CacheKey => "cache_key",
        LockKey => "lock_key",
        EventTopic => "event_topic",
        PermCode => "perm_code",
        Component => "component",
        Store => "store",
        InterfaceTrait => "interface_trait",
        MacroCall => "macro_call",
        TestCase => "test_case",
    }
}

sql_enum! {
    pub enum NodeRole {
        Controller => "controller",
        Service => "service",
        Repository => "repository",
        MapperXml => "mapper_xml",
        Entity => "entity",
        Dto => "dto",
        EnumDef => "enum_def",
        FePage => "fe_page",
        FeComponent => "fe_component",
        FeApi => "fe_api",
        FeStore => "fe_store",
        Gateway => "gateway",
        DbTable => "db_table",
        RpcProto => "rpc_proto",
        JobConsumer => "job_consumer",
        AspectGuard => "aspect_guard",
        ChannelKey => "channel_key",
        TestSuite => "test_suite",
        SharedUtil => "shared_util",
    }
}

sql_enum! {
    pub enum Provenance {
        Oxc => "oxc",
        Syn => "syn",
        Treesitter => "treesitter",
        SfcSlicer => "sfc_slicer",
        XmlAst => "xml_ast",
        SqlAst => "sql_ast",
        GatewayCfg => "gateway_cfg",
        Openapi => "openapi",
        Proto => "proto",
        Sqlx => "sqlx",
        Scip => "scip",
        GitCochange => "git_cochange",
    }
}

sql_enum! {
    pub enum Confidence {
        Exact => "EXACT",
        Inferred => "INFERRED",
        BlindSpot => "BLIND_SPOT",
    }
}

sql_enum! {
    pub enum EdgeRelation {
        CallsHttp => "CALLS_HTTP",
        RewritesRoute => "REWRITES_ROUTE",
        TauriInvoke => "TAURI_INVOKE",
        CallsServerAction => "CALLS_SERVER_ACTION",
        ImplementsGrpc => "IMPLEMENTS_GRPC",
        CallsGrpc => "CALLS_GRPC",
        AcceptsType => "ACCEPTS_TYPE",
        ReturnsType => "RETURNS_TYPE",
        BindsXml => "BINDS_XML",
        Implements => "IMPLEMENTS",
        EmbedsStruct => "EMBEDS_STRUCT",
        ReExports => "RE_EXPORTS",
        DispatchesEnum => "DISPATCHES_ENUM",
        ReadsTable => "READS_TABLE",
        WritesTable => "WRITES_TABLE",
        ReadsStore => "READS_STORE",
        WritesStore => "WRITES_STORE",
        ReadsCache => "READS_CACHE",
        EvictsCache => "EVICTS_CACHE",
        LocksKey => "LOCKS_KEY",
        PublishesEvent => "PUBLISHES_EVENT",
        ConsumesEvent => "CONSUMES_EVENT",
        GuardsAuth => "GUARDS_AUTH",
        AdvisesAop => "ADVISES_AOP",
        TestsTarget => "TESTS_TARGET",
        CochangesWith => "COCHANGES_WITH",
    }
}

sql_enum! {
    pub enum RegionKind {
        PageSkeleton => "page_skeleton",
        UiModal => "ui_modal",
        UiForm => "ui_form",
        UiTable => "ui_table",
        UiSection => "ui_section",
        StateDecl => "state_decl",
        HandlerFn => "handler_fn",
        ComputedWatch => "computed_watch",
        StyleBlock => "style_block",
    }
}

sql_enum! {
    pub enum ChecklistKind {
        TouchedSource => "TOUCHED_SOURCE",
        CoupledBreak => "COUPLED_BREAK",
        CoupledReminder => "COUPLED_REMINDER",
        ReqRuleActive => "REQ_RULE_ACTIVE",
        PendingPeer => "PENDING_PEER",
    }
}

sql_enum! {
    pub enum ChecklistSeverity {
        High => "HIGH",
        Medium => "MEDIUM",
    }
}

sql_enum! {
    pub enum ChecklistStatus {
        Touched => "TOUCHED",
        Synced => "SYNCED",
        Broken => "BROKEN",
        Reminded => "REMINDED",
        PendingPeer => "PENDING_PEER",
    }
}

sql_enum! {
    pub enum ReqStatus {
        Planned => "PLANNED",
        Active => "ACTIVE",
        Superseded => "SUPERSEDED",
        Retired => "RETIRED",
    }
}

sql_enum! {
    pub enum AnchorBindState {
        Bound => "BOUND",
        NeedsReview => "NEEDS_REVIEW",
        Retired => "RETIRED",
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NodeRow {
    pub node_id: String,
    pub file: String,
    pub kind: NodeKind,
    pub role: NodeRole,
    pub name: String,
    pub start_line: usize,
    pub end_line: usize,
    pub platform_tag: String,
    pub provenance: Provenance,
    pub confidence: Confidence,
    pub meta_json: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EdgeRow {
    pub src_id: String,
    pub dst_id: String,
    pub relation: EdgeRelation,
    pub confidence: Confidence,
    pub evidence: String,
    pub meta_json: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PageRegionRow {
    pub region_id: String,
    pub file: String,
    pub region_kind: RegionKind,
    pub label: String,
    pub start_line: usize,
    pub end_line: usize,
    pub platform_tag: String,
    pub reads_vars_json: String,
    pub writes_vars_json: String,
    pub calls_nodes_json: String,
    pub meta_json: String,
    pub ast_fingerprint: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtractedUnit {
    pub nodes: Vec<NodeRow>,
    pub edges: Vec<EdgeRow>,
    pub regions: Vec<PageRegionRow>,
}

impl ExtractedUnit {
    pub fn merge(&mut self, other: ExtractedUnit) {
        self.nodes.extend(other.nodes);
        self.edges.extend(other.edges);
        self.regions.extend(other.regions);
    }
}
