#!/usr/bin/env python3
"""Reproducible Cross-Layer Omission & False-Alarm Benchmark (`Benchmark Schema v1`).

Evaluates post-edit cross-layer omission detection across:
  - 10 real production cross-layer omission faults (F01..F10) spanning SQL DDL, JPA/MyBatis-Plus Entity,
    MyBatis XML `<resultMap>` & bound statements, Enum -> `@Scheduled` job, Table write -> `@Scheduled`
    bypass writer, Pinia Store -> Router guard mutator, Backend HTTP route -> Frontend Axios caller,
    RabbitMQ publisher -> `@RabbitListener` consumer, Redis cache writer -> cache evictor, and
    Backend `@PreAuthorize` -> Frontend `v-hasPermi` RBAC permission code.
  - 6 clean everyday edits (N01..N06: comment/Javadoc edit, read-only method edit inside a write service,
    inline `@Select` mapper method, `@TableField(exist = false)` transient field, additive new Controller
    endpoint, and a properly synchronized full-stack RBAC + Mapper/XML edit) to measure False-Alarm Rate.

Compares 4 methods on the exact same Git diffs:
  1. `compiler_and_syntax_gate`: Language syntax & static intra-layer contract check (SQL/Java/XML/TS/Vue).
  2. `direct_call_graph_1hop` (and optional real `codebase-memory-mcp 0.12.1` `trace_path(mode="calls")`):
     Alerts if a modified function's direct 1-hop call-graph neighbor file was untouched.
  3. `naive_import_1hop_guard`: Alerts if any 1-hop static `import` neighbor of an edited file was untouched.
  4. `cotouch_check_diff`: `cotouch check-diff` (Zero-Doc Mode, 0 hand-written markdown docs).
"""
from __future__ import annotations

import argparse
import collections
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from cotouch import __version__  # noqa: E402
from cotouch.check_diff import run_check_diff  # noqa: E402
from cotouch.profile import load_profile  # noqa: E402
from cotouch.scan import build_code_graph_payload, scan  # noqa: E402


BASELINE_FILES: dict[str, str] = {
    "db/migration/V1__init.sql": (
        "CREATE TABLE trade_order (\n"
        "  id BIGINT PRIMARY KEY,\n"
        "  status VARCHAR(32) NOT NULL,\n"
        "  amount_cents INT NOT NULL\n"
        ");\n"
    ),
    "src/main/java/acme/trade/TradeOrderDO.java": (
        "package acme.trade;\n"
        "import com.baomidou.mybatisplus.annotation.TableField;\n"
        "import com.baomidou.mybatisplus.annotation.TableName;\n\n"
        "@TableName(\"trade_order\")\n"
        "public class TradeOrderDO {\n"
        "  private Long id;\n"
        "  private String status;\n"
        "  private Integer amountCents;\n"
        "  public void setStatus(String s) { this.status = s; }\n"
        "}\n"
    ),
    "src/main/java/acme/trade/OrderStatusEnum.java": (
        "package acme.trade;\n\n"
        "public enum OrderStatusEnum {\n"
        "  CREATED,\n"
        "  PAID,\n"
        "  CANCELLED;\n"
        "}\n"
    ),
    "src/main/java/acme/trade/OrderMapper.java": (
        "package acme.trade;\n"
        "import org.apache.ibatis.annotations.Mapper;\n"
        "import org.apache.ibatis.annotations.Select;\n\n"
        "@Mapper\n"
        "public interface OrderMapper {\n"
        "  TradeOrderDO selectById(Long id);\n"
        "  int updateStatus(TradeOrderDO row);\n"
        "}\n"
    ),
    "src/main/resources/mapper/OrderMapper.xml": (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<mapper namespace=\"acme.trade.OrderMapper\">\n"
        "  <resultMap id=\"BaseResultMap\" type=\"acme.trade.TradeOrderDO\">\n"
        "    <id column=\"id\" property=\"id\"/>\n"
        "    <result column=\"status\" property=\"status\"/>\n"
        "    <result column=\"amount_cents\" property=\"amountCents\"/>\n"
        "  </resultMap>\n"
        "  <select id=\"selectById\" resultMap=\"BaseResultMap\">\n"
        "    SELECT id, status, amount_cents FROM trade_order WHERE id = #{id}\n"
        "  </select>\n"
        "  <update id=\"updateStatus\">\n"
        "    UPDATE trade_order SET status = #{status} WHERE id = #{id}\n"
        "  </update>\n"
        "</mapper>\n"
    ),
    "src/main/java/acme/trade/TradeOrderService.java": (
        "package acme.trade;\n"
        "import org.springframework.data.redis.core.StringRedisTemplate;\n"
        "import org.springframework.stereotype.Service;\n\n"
        "@Service\n"
        "public class TradeOrderService {\n"
        "  private final OrderMapper orderMapper;\n"
        "  private final StringRedisTemplate redisTemplate;\n\n"
        "  public TradeOrderService(OrderMapper orderMapper, StringRedisTemplate redisTemplate) {\n"
        "    this.orderMapper = orderMapper;\n"
        "    this.redisTemplate = redisTemplate;\n"
        "  }\n\n"
        "  public TradeOrderDO getOrderSummary(Long id) {\n"
        "    return orderMapper.selectById(id);\n"
        "  }\n\n"
        "  public void payOrder(Long id) {\n"
        "    TradeOrderDO row = new TradeOrderDO();\n"
        "    OrderStatusEnum target = OrderStatusEnum.PAID;\n"
        "    orderMapper.updateStatus(row);\n"
        "  }\n\n"
        "  public void cancelOrder(Long id) {\n"
        "    TradeOrderDO row = new TradeOrderDO();\n"
        "    orderMapper.updateStatus(row);\n"
        "    redisTemplate.delete(\"trade:order:detail\");\n"
        "  }\n"
        "}\n"
    ),
    "src/main/java/acme/trade/OrderQueryService.java": (
        "package acme.trade;\n"
        "import org.springframework.data.redis.core.StringRedisTemplate;\n"
        "import org.springframework.stereotype.Service;\n\n"
        "@Service\n"
        "public class OrderQueryService {\n"
        "  private final OrderMapper orderMapper;\n"
        "  private final StringRedisTemplate redisTemplate;\n\n"
        "  public OrderQueryService(OrderMapper orderMapper, StringRedisTemplate redisTemplate) {\n"
        "    this.orderMapper = orderMapper;\n"
        "    this.redisTemplate = redisTemplate;\n"
        "  }\n\n"
        "  public TradeOrderDO getDetail(Long id) {\n"
        "    String cached = redisTemplate.opsForValue().get(\"trade:order:detail\");\n"
        "    TradeOrderDO row = orderMapper.selectById(id);\n"
        "    redisTemplate.opsForValue().set(\"trade:order:detail\", String.valueOf(row));\n"
        "    return row;\n"
        "  }\n"
        "}\n"
    ),
    "src/main/java/acme/job/OrderExpireJob.java": (
        "package acme.job;\n"
        "import acme.trade.OrderMapper;\n"
        "import acme.trade.OrderStatusEnum;\n"
        "import acme.trade.TradeOrderDO;\n"
        "import org.springframework.scheduling.annotation.Scheduled;\n"
        "import org.springframework.stereotype.Component;\n\n"
        "@Component\n"
        "public class OrderExpireJob {\n"
        "  private final OrderMapper orderMapper;\n\n"
        "  public OrderExpireJob(OrderMapper orderMapper) {\n"
        "    this.orderMapper = orderMapper;\n"
        "  }\n\n"
        "  @Scheduled(cron = \"0 */5 * * * ?\")\n"
        "  public void closeExpiredOrders() {\n"
        "    OrderStatusEnum expiredFrom = OrderStatusEnum.CREATED;\n"
        "    orderMapper.updateStatus(new TradeOrderDO());\n"
        "  }\n"
        "}\n"
    ),
    "src/main/java/acme/mq/NotifyDispatchService.java": (
        "package acme.mq;\n"
        "import org.springframework.amqp.rabbit.core.RabbitTemplate;\n"
        "import org.springframework.stereotype.Service;\n\n"
        "@Service\n"
        "public class NotifyDispatchService {\n"
        "  private final RabbitTemplate rabbitTemplate;\n\n"
        "  public NotifyDispatchService(RabbitTemplate rabbitTemplate) {\n"
        "    this.rabbitTemplate = rabbitTemplate;\n"
        "  }\n\n"
        "  public void publishOrderPaid(Long orderId) {\n"
        "    rabbitTemplate.convertAndSend(\"order.paid.queue\", String.valueOf(orderId));\n"
        "  }\n"
        "}\n"
    ),
    "src/main/java/acme/mq/PointsGrantConsumer.java": (
        "package acme.mq;\n"
        "import org.springframework.amqp.rabbit.annotation.RabbitListener;\n"
        "import org.springframework.stereotype.Component;\n\n"
        "@Component\n"
        "public class PointsGrantConsumer {\n"
        "  @RabbitListener(queues = \"order.paid.queue\")\n"
        "  public void onOrderPaid(String payload) {\n"
        "    Long.valueOf(payload);\n"
        "  }\n"
        "}\n"
    ),
    "src/main/java/acme/web/OrderController.java": (
        "package acme.web;\n"
        "import acme.trade.TradeOrderDO;\n"
        "import acme.trade.TradeOrderService;\n"
        "import org.springframework.security.access.prepost.PreAuthorize;\n"
        "import org.springframework.web.bind.annotation.GetMapping;\n"
        "import org.springframework.web.bind.annotation.PostMapping;\n"
        "import org.springframework.web.bind.annotation.RequestMapping;\n"
        "import org.springframework.web.bind.annotation.RestController;\n\n"
        "@RestController\n"
        "@RequestMapping(\"/api/orders\")\n"
        "public class OrderController {\n"
        "  private final TradeOrderService tradeOrderService;\n\n"
        "  public OrderController(TradeOrderService tradeOrderService) {\n"
        "    this.tradeOrderService = tradeOrderService;\n"
        "  }\n\n"
        "  @GetMapping(\"/summary\")\n"
        "  public TradeOrderDO summary(Long id) {\n"
        "    return tradeOrderService.getOrderSummary(id);\n"
        "  }\n\n"
        "  @PostMapping(\"/refund\")\n"
        "  @PreAuthorize(\"@ss.hasPermi('trade:order:refund')\")\n"
        "  public void refund(Long id) {\n"
        "    tradeOrderService.cancelOrder(id);\n"
        "  }\n"
        "}\n"
    ),
    "web/src/store/useAuthStore.ts": (
        "import { defineStore } from 'pinia'\n\n"
        "export const useAuthStore = defineStore('auth-session', {\n"
        "  state: () => ({\n"
        "    token: '',\n"
        "    roles: [] as string[],\n"
        "  }),\n"
        "  actions: {\n"
        "    setToken(next: string) {\n"
        "      this.token = next\n"
        "    },\n"
        "  },\n"
        "})\n"
    ),
    "web/src/router/permissionGuard.ts": (
        "import { useAuthStore } from '../store/useAuthStore'\n\n"
        "export function installPermissionGuard(router: any) {\n"
        "  router.beforeEach((to: any, _from: any, next: any) => {\n"
        "    const authStore = useAuthStore()\n"
        "    if (to.query.token) {\n"
        "      authStore.$patch({ token: String(to.query.token) })\n"
        "    }\n"
        "    next()\n"
        "  })\n"
        "}\n"
    ),
    "web/src/api/orderApi.ts": (
        "import axios from 'axios'\n\n"
        "export function fetchOrderSummary(id: number) {\n"
        "  return axios.get('/api/orders/summary', { params: { id } })\n"
        "}\n\n"
        "export function requestOrderRefund(id: number) {\n"
        "  return axios.post('/api/orders/refund', { id })\n"
        "}\n"
    ),
    "web/src/views/OrderRefund.vue": (
        "<template>\n"
        "  <div class=\"refund-panel\">\n"
        "    <button v-hasPermi=\"['trade:order:refund']\" @click=\"onRefund\">Refund</button>\n"
        "  </div>\n"
        "</template>\n"
        "<script setup lang=\"ts\">\n"
        "import { useAuthStore } from '../store/useAuthStore'\n"
        "import { requestOrderRefund } from '../api/orderApi'\n\n"
        "const authStore = useAuthStore()\n"
        "async function onRefund() {\n"
        "  if (authStore.token) {\n"
        "    await requestOrderRefund(1)\n"
        "  }\n"
        "}\n"
        "</script>\n"
    ),
}


SCENARIOS: list[dict[str, Any]] = [
    # ---------------- 10 REAL CROSS-LAYER OMISSION FAULTS ----------------
    {
        "id": "F01_UNBOUND_MAPPER_XML",
        "kind": "fault",
        "title": "MyBatis Mapper interface adds method missing in bound XML",
        "titleZh": "Mapper 接口新增方法，漏写 MyBatis XML `<update>` 语句",
        "expectedCode": "UNBOUND_MAPPER_XML_METHOD",
        "expectedMissingFile": "src/main/resources/mapper/OrderMapper.xml",
        "edits": {
            "src/main/java/acme/trade/OrderMapper.java": (
                "package acme.trade;\n"
                "import org.apache.ibatis.annotations.Mapper;\n"
                "import org.apache.ibatis.annotations.Select;\n\n"
                "@Mapper\n"
                "public interface OrderMapper {\n"
                "  TradeOrderDO selectById(Long id);\n"
                "  int updateStatus(TradeOrderDO row);\n"
                "  int lockPendingOrder(Long id);\n"
                "}\n"
            ),
        },
    },
    {
        "id": "F02_DDL_COLUMN_UNSYNCED",
        "kind": "fault",
        "title": "SQL migration adds table column missing from mapped Entity",
        "titleZh": "SQL 迁移脚本新增表字段，Entity 实体类漏加属性",
        "expectedCode": "DDL_COLUMN_UNSYNCED",
        "expectedMissingFile": "src/main/java/acme/trade/TradeOrderDO.java",
        "edits": {
            "db/migration/V2__add_risk_flag.sql": (
                "ALTER TABLE trade_order ADD COLUMN risk_flag VARCHAR(16);\n"
            ),
        },
    },
    {
        "id": "F03_ENTITY_RESULTMAP_UNSYNCED",
        "kind": "fault",
        "title": "Entity adds persisted field missing from explicit XML <resultMap>",
        "titleZh": "Entity 新增持久化字段，XML 显式 `<resultMap>` 漏加映射（查询恒为 null）",
        "expectedCode": "ENTITY_FIELD_UNSYNCED",
        "expectedMissingFile": "src/main/resources/mapper/OrderMapper.xml",
        "edits": {
            "src/main/java/acme/trade/TradeOrderDO.java": (
                "package acme.trade;\n"
                "import com.baomidou.mybatisplus.annotation.TableField;\n"
                "import com.baomidou.mybatisplus.annotation.TableName;\n\n"
                "@TableName(\"trade_order\")\n"
                "public class TradeOrderDO {\n"
                "  private Long id;\n"
                "  private String status;\n"
                "  private Integer amountCents;\n"
                "  private Integer couponCents;\n"
                "  public void setStatus(String s) { this.status = s; }\n"
                "}\n"
            ),
        },
    },
    {
        "id": "F04_ENUM_CRON_UNTOUCHED",
        "kind": "fault",
        "title": "Order status Enum adds new state while @Scheduled timeout job is untouched",
        "titleZh": "状态枚举新增中间态，后台 `@Scheduled` 定时扫描任务未同步处理",
        "expectedCode": "ENUM_CONSUMER_UNTOUCHED",
        "expectedMissingFile": "src/main/java/acme/job/OrderExpireJob.java",
        "edits": {
            "src/main/java/acme/trade/OrderStatusEnum.java": (
                "package acme.trade;\n\n"
                "public enum OrderStatusEnum {\n"
                "  CREATED,\n"
                "  WAIT_RISK_AUDIT,\n"
                "  PAID,\n"
                "  CANCELLED;\n"
                "}\n"
            ),
        },
    },
    {
        "id": "F05_TABLE_BYPASS_CRON_UNTOUCHED",
        "kind": "fault",
        "title": "Order service modifies table status write rule while @Scheduled bypass writer is untouched",
        "titleZh": "业务 Service 修改写表状态规则，绕过它的 `@Scheduled` 定时写表任务未同步",
        "expectedCode": "BYPASS_WRITER_UNTOUCHED",
        "expectedMissingFile": "src/main/java/acme/job/OrderExpireJob.java",
        "edits": {
            "src/main/java/acme/trade/TradeOrderService.java": BASELINE_FILES[
                "src/main/java/acme/trade/TradeOrderService.java"
            ].replace(
                "    OrderStatusEnum target = OrderStatusEnum.PAID;\n    orderMapper.updateStatus(row);",
                "    OrderStatusEnum target = OrderStatusEnum.PAID;\n    row.setStatus(\"PAID_VERIFIED\");\n    orderMapper.updateStatus(row);",
            ),
        },
    },
    {
        "id": "F06_PINIA_STORE_GUARD_BYPASS",
        "kind": "fault",
        "title": "Pinia store changes auth state structure while router guard $patch mutator is untouched",
        "titleZh": "前端修改 Pinia Store 状态结构，路由守卫 `beforeEach` 绕过写入处未同步",
        "expectedCode": "STORE_BYPASS_MUTATOR_UNTOUCHED",
        "expectedMissingFile": "web/src/router/permissionGuard.ts",
        "edits": {
            "web/src/store/useAuthStore.ts": (
                "import { defineStore } from 'pinia'\n\n"
                "export const useAuthStore = defineStore('auth-session', {\n"
                "  state: () => ({\n"
                "    accessToken: '',\n"
                "    roles: [] as string[],\n"
                "  }),\n"
                "  actions: {\n"
                "    setToken(next: string) {\n"
                "      this.accessToken = next\n"
                "    },\n"
                "  },\n"
                "})\n"
            ),
        },
    },
    {
        "id": "F07_BE_ROUTE_FE_CALLER_DRIFT",
        "kind": "fault",
        "title": "Backend Controller renames HTTP route path while frontend Axios caller is untouched",
        "titleZh": "后端 Controller 修改接口路由路径，前端 Axios 调用方未同步（线上 404）",
        "expectedCode": "FRONTEND_API_CONTRACT_UNSYNCED",
        "expectedMissingFile": "web/src/api/orderApi.ts",
        "edits": {
            "src/main/java/acme/web/OrderController.java": BASELINE_FILES[
                "src/main/java/acme/web/OrderController.java"
            ].replace('@PostMapping("/refund")', '@PostMapping("/v2/refund")'),
        },
    },
    {
        "id": "F08_MQ_PUBLISHER_CONSUMER_DRIFT",
        "kind": "fault",
        "title": "RabbitMQ publisher changes message payload format while @RabbitListener consumer is untouched",
        "titleZh": "MQ 发送端修改消息载荷格式，零 import 耦合的 `@RabbitListener` 消费端未同步",
        "expectedCode": "EVENT_CONSUMER_UNTOUCHED",
        "expectedMissingFile": "src/main/java/acme/mq/PointsGrantConsumer.java",
        "edits": {
            "src/main/java/acme/mq/NotifyDispatchService.java": BASELINE_FILES[
                "src/main/java/acme/mq/NotifyDispatchService.java"
            ].replace(
                'rabbitTemplate.convertAndSend("order.paid.queue", String.valueOf(orderId));',
                'rabbitTemplate.convertAndSend("order.paid.queue", "{\\"orderId\\":" + orderId + "}");',
            ),
        },
    },
    {
        "id": "F09_REDIS_CACHE_EVICT_DRIFT",
        "kind": "fault",
        "title": "Redis cache writer alters cached value serialization while coupled cache evictor/writer is untouched",
        "titleZh": "修改 Redis 缓存写入结构/序列化逻辑，耦合的同一缓存 Key 清理方未核对",
        "expectedCode": "CACHE_CHANNEL_UNTOUCHED",
        "expectedMissingFile": "src/main/java/acme/trade/TradeOrderService.java",
        "edits": {
            "src/main/java/acme/trade/OrderQueryService.java": BASELINE_FILES[
                "src/main/java/acme/trade/OrderQueryService.java"
            ].replace(
                'redisTemplate.opsForValue().set("trade:order:detail", String.valueOf(row));',
                'redisTemplate.opsForValue().set("trade:order:detail", "v2:" + String.valueOf(row));',
            ),
        },
    },
    {
        "id": "F10_RBAC_PERMISSION_DRIFT",
        "kind": "fault",
        "title": "Backend @PreAuthorize renames permission code while Vue v-hasPermi button is untouched",
        "titleZh": "后端 `@PreAuthorize` 修改权限码，前端 Vue `v-hasPermi` 按钮权限码未同步",
        "expectedCode": "PERMISSION_CODE_UNSYNCED",
        "expectedMissingFile": "web/src/views/OrderRefund.vue",
        "edits": {
            "src/main/java/acme/web/OrderController.java": BASELINE_FILES[
                "src/main/java/acme/web/OrderController.java"
            ].replace("trade:order:refund", "trade:order:chargeback"),
        },
    },
    # ---------------- 6 CLEAN NEGATIVE-CONTROL EDITS (MUST NOT FALSE-ALARM) ----------------
    {
        "id": "N01_COMMENT_ONLY_EDIT",
        "kind": "clean",
        "title": "Comment / Javadoc clarification inside core write service",
        "titleZh": "正常改动：在核心写表 Service 里补充注释说明",
        "edits": {
            "src/main/java/acme/trade/TradeOrderService.java": BASELINE_FILES[
                "src/main/java/acme/trade/TradeOrderService.java"
            ].replace(
                "  public void payOrder(Long id) {",
                "  // Payment transition SLA: idempotent within 5 minutes\n  public void payOrder(Long id) {",
            ),
        },
    },
    {
        "id": "N02_READ_METHOD_IN_WRITE_SERVICE",
        "kind": "clean",
        "title": "Edit pure read-only query method inside a service that also has write/cache methods",
        "titleZh": "正常改动：只修改写表 Service 里的纯查询方法 `getOrderSummary`",
        "edits": {
            "src/main/java/acme/trade/TradeOrderService.java": BASELINE_FILES[
                "src/main/java/acme/trade/TradeOrderService.java"
            ].replace(
                "    return orderMapper.selectById(id);",
                "    if (id == null) { return null; }\n    return orderMapper.selectById(id);",
            ),
        },
    },
    {
        "id": "N03_INLINE_SELECT_ANNOTATION_MAPPER",
        "kind": "clean",
        "title": "Add inline @Select method to MyBatis Mapper (no XML statement needed)",
        "titleZh": "正常改动：Mapper 接口新增带 `@Select` 注解的方法（无需写 XML）",
        "edits": {
            "src/main/java/acme/trade/OrderMapper.java": (
                "package acme.trade;\n"
                "import org.apache.ibatis.annotations.Mapper;\n"
                "import org.apache.ibatis.annotations.Select;\n\n"
                "@Mapper\n"
                "public interface OrderMapper {\n"
                "  TradeOrderDO selectById(Long id);\n"
                "  int updateStatus(TradeOrderDO row);\n"
                "  @Select(\"SELECT COUNT(1) FROM trade_order\")\n"
                "  long countAll();\n"
                "}\n"
            ),
        },
    },
    {
        "id": "N04_TRANSIENT_ENTITY_FIELD",
        "kind": "clean",
        "title": "Add @TableField(exist = false) non-persisted UI field to Entity",
        "titleZh": "正常改动：Entity 新增 `@TableField(exist = false)` 非数据库临时字段",
        "edits": {
            "src/main/java/acme/trade/TradeOrderDO.java": (
                "package acme.trade;\n"
                "import com.baomidou.mybatisplus.annotation.TableField;\n"
                "import com.baomidou.mybatisplus.annotation.TableName;\n\n"
                "@TableName(\"trade_order\")\n"
                "public class TradeOrderDO {\n"
                "  private Long id;\n"
                "  private String status;\n"
                "  private Integer amountCents;\n"
                "  @TableField(exist = false)\n"
                "  private String statusDisplayLabel;\n"
                "  public void setStatus(String s) { this.status = s; }\n"
                "}\n"
            ),
        },
    },
    {
        "id": "N05_ADDITIVE_NEW_CONTROLLER_ENDPOINT",
        "kind": "clean",
        "title": "Add a brand-new @GetMapping endpoint to Controller without altering existing routes",
        "titleZh": "正常改动：Controller 新增一个独立查询接口（未破坏原有前端接口）",
        "edits": {
            "src/main/java/acme/web/OrderController.java": BASELINE_FILES[
                "src/main/java/acme/web/OrderController.java"
            ].replace(
                "  @GetMapping(\"/summary\")",
                "  @GetMapping(\"/health\")\n  public String health() { return \"ok\"; }\n\n  @GetMapping(\"/summary\")",
            ),
        },
    },
    {
        "id": "N06_SYNCED_FULLSTACK_RBAC_AND_MAPPER",
        "kind": "clean",
        "title": "Properly synchronized multi-layer commit (Backend @PreAuthorize + Vue v-hasPermi + Mapper + XML)",
        "titleZh": "正常改动：前后端权限码与 Mapper + XML 均已完整同步修改",
        "edits": {
            "src/main/java/acme/web/OrderController.java": BASELINE_FILES[
                "src/main/java/acme/web/OrderController.java"
            ].replace("trade:order:refund", "trade:order:chargeback"),
            "web/src/views/OrderRefund.vue": BASELINE_FILES[
                "web/src/views/OrderRefund.vue"
            ].replace("trade:order:refund", "trade:order:chargeback"),
            "src/main/java/acme/trade/OrderMapper.java": (
                "package acme.trade;\n"
                "import org.apache.ibatis.annotations.Mapper;\n"
                "import org.apache.ibatis.annotations.Select;\n\n"
                "@Mapper\n"
                "public interface OrderMapper {\n"
                "  TradeOrderDO selectById(Long id);\n"
                "  int updateStatus(TradeOrderDO row);\n"
                "  int lockPendingOrder(Long id);\n"
                "}\n"
            ),
            "src/main/resources/mapper/OrderMapper.xml": BASELINE_FILES[
                "src/main/resources/mapper/OrderMapper.xml"
            ].replace(
                "</mapper>",
                "  <update id=\"lockPendingOrder\">\n    UPDATE trade_order SET status = 'LOCKED' WHERE id = #{id}\n  </update>\n</mapper>",
            ),
        },
    },
]


def _rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(
            path,
            onerror=lambda fn, p, _: (os.chmod(p, stat.S_IWRITE), fn(p)),
        )


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return res.stdout


def _check_compiler_and_syntax(repo: Path, edited_files: list[str]) -> list[str]:
    """Static syntax & intra-file structural checks (XML well-formedness, balanced braces, valid SQL/Java/TS headers)."""
    errors: list[str] = []
    for rel in edited_files:
        fp = repo / rel
        if not fp.is_file():
            continue
        txt = fp.read_text(encoding="utf-8")
        if rel.endswith(".xml"):
            try:
                ET.fromstring(txt)
            except ET.ParseError as exc:
                errors.append(f"{rel}: {exc}")
        elif rel.endswith((".java", ".ts")):
            if txt.count("{") != txt.count("}") or txt.count("(") != txt.count(")"):
                errors.append(f"{rel}: unbalanced delimiters")
        elif rel.endswith(".vue"):
            if "<template>" not in txt or "</template>" not in txt:
                errors.append(f"{rel}: invalid Vue SFC template")
        elif rel.endswith(".sql"):
            if not re.search(r"\b(?:CREATE|ALTER|INSERT|UPDATE|DELETE)\b", txt, re.I):
                errors.append(f"{rel}: invalid SQL statement")
    return errors


def _build_static_import_and_call_neighbors(
    cg: dict[str, Any],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Build standard 1-hop file-level `import` neighbors and `direct function/method call` neighbors."""
    nodes = cg.get("nodes") or {}
    edges = cg.get("edges") or []
    import_adj: dict[str, set[str]] = collections.defaultdict(set)
    call_adj: dict[str, set[str]] = collections.defaultdict(set)

    # Map Java FQN / TS relative imports strictly via static language imports
    for e in edges:
        sf = (nodes.get(e["source"]) or {}).get("file", "")
        tf = (nodes.get(e["target"]) or {}).get("file", "")
        if not sf or not tf or sf == tf:
            continue
        rel = e["relation"]
        if rel in ("DEPENDS_ON", "IMPLEMENTS", "EXTENDS", "USES_ENUM", "CALLS_REPO", "CALLS_REPO_WRITE", "MANAGES_ENTITY"):
            # XML files have no Java/TS language `import` statement
            if not sf.endswith(".xml") and not tf.endswith(".xml") and not sf.endswith(".sql") and not tf.endswith(".sql"):
                import_adj[sf].add(tf)
                import_adj[tf].add(sf)
        if rel in ("CALLS_REPO", "CALLS_REPO_WRITE") or (
            rel == "DEPENDS_ON" and not sf.endswith(".xml") and not tf.endswith(".xml")
            and any(sf.endswith(ext) and tf.endswith(ext) for ext in (".java", ".ts", ".vue"))
            and "Service" in sf + tf
        ):
            call_adj[sf].add(tf)
            call_adj[tf].add(sf)
    return import_adj, call_adj


def _extract_cbm_neighbors(
    repo: Path,
    all_files: set[str],
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, Any]]:
    """Query real `codebase-memory-mcp` (`mode='full'`) for both its native `CALLS` graph and full structural graph."""
    from run_oss_benchmark import extract_codebase_memory_graph
    cbm = extract_codebase_memory_graph(repo, all_files, cbm_mode="full")
    call_adj: dict[str, set[str]] = collections.defaultdict(set)
    full_adj: dict[str, set[str]] = collections.defaultdict(set)
    for src, nbrs in (cbm.get("callAdj") or {}).items():
        for dst in nbrs:
            if src != dst:
                call_adj[src].add(dst)
                call_adj[dst].add(src)
    for src, nbrs in (cbm.get("fileAdj") or {}).items():
        for dst in nbrs:
            if src != dst:
                full_adj[src].add(dst)
                full_adj[dst].add(src)
    meta = {
        "version": cbm.get("version"),
        "indexMode": cbm.get("indexMode"),
        "monitoredCrossFileStructuralEdges": cbm.get("monitoredCrossFileStructuralEdges"),
        "structuralEdgeBreakdown": cbm.get("structuralEdgeBreakdown"),
        "codeToDatabaseTableEdges": cbm.get("codeToDatabaseTableEdges"),
    }
    return call_adj, full_adj, meta


def run_omission_suite(with_cbm: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    tmp_root = Path(tempfile.mkdtemp(prefix="cotouch_omission_bench_"))
    try:
        for rel, content in BASELINE_FILES.items():
            fp = tmp_root / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")

        _git(tmp_root, "init", "-q")
        _git(tmp_root, "config", "user.email", "bench@example.com")
        _git(tmp_root, "config", "user.name", "Benchmark")
        _git(tmp_root, "add", "-A")
        _git(tmp_root, "commit", "-qm", "baseline")

        prof = load_profile(tmp_root, tmp_root / "docs/cotouch", required=False)
        base_inv = scan(tmp_root, prof, {}, use_cache=True)
        base_cg = build_code_graph_payload(base_inv)
        import_adj, static_call_adj = _build_static_import_and_call_neighbors(base_cg)
        cbm_call_adj: dict[str, set[str]] | None = None
        cbm_full_adj: dict[str, set[str]] | None = None
        cbm_meta: dict[str, Any] | None = None
        if with_cbm:
            cbm_call_adj, cbm_full_adj, cbm_meta = _extract_cbm_neighbors(tmp_root, set(BASELINE_FILES))

        methods = [
            "compiler_and_syntax_gate",
            "direct_call_graph_1hop",
            "naive_import_1hop_guard",
            "cotouch_check_diff",
        ]
        if cbm_call_adj is not None:
            methods = [
                "compiler_and_syntax_gate",
                "direct_call_graph_1hop",
                "codebase_memory_mcp_calls_1hop",
                "codebase_memory_mcp_full_graph_1hop",
                "naive_import_1hop_guard",
                "cotouch_check_diff",
            ]

        per_case: list[dict[str, Any]] = []
        stats: dict[str, dict[str, int]] = {
            m: {"tp": 0, "fn": 0, "fp": 0, "tn": 0, "exactTargetHits": 0}
            for m in methods
        }

        for sc in SCENARIOS:
            # Reset working tree cleanly to baseline commit
            _git(tmp_root, "reset", "--hard", "-q", "HEAD")
            _git(tmp_root, "clean", "-fdq")

            edited_set = set(sc["edits"].keys())
            for rel, new_content in sc["edits"].items():
                fp = tmp_root / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(new_content, encoding="utf-8")

            # 1. Compiler & syntax check
            comp_errs = _check_compiler_and_syntax(tmp_root, sorted(edited_set))

            # 2. Direct 1-hop call-graph untouched-neighbor guard
            call_flagged = sorted({
                nbr for f in edited_set for nbr in static_call_adj.get(f, ()) if nbr not in edited_set
            })

            # 2b. Optional real codebase-memory-mcp 1-hop call-trace & full structural graph untouched-neighbor guards
            cbm_flagged: list[str] = []
            cbm_full_flagged: list[str] = []
            if cbm_call_adj is not None and cbm_full_adj is not None:
                cbm_flagged = sorted({
                    nbr for f in edited_set for nbr in cbm_call_adj.get(f, ()) if nbr not in edited_set
                })
                cbm_full_flagged = sorted({
                    nbr for f in edited_set for nbr in cbm_full_adj.get(f, ()) if nbr not in edited_set
                })

            # 3. Naive 1-hop static import untouched-neighbor guard
            imp_flagged = sorted({
                nbr for f in edited_set for nbr in import_adj.get(f, ()) if nbr not in edited_set
            })

            # 4. `cotouch check-diff` (incremental Zero-Doc scan + diff check)
            inv_now = scan(tmp_root, prof, {}, use_cache=True)
            cg_now = build_code_graph_payload(inv_now)
            cd_res = run_check_diff(tmp_root, prof, tmp_root / "docs/cotouch", cg_now)
            cotouch_flagged = sorted({f["missingFile"] for f in cd_res["findings"]})
            cotouch_codes = sorted({f["code"] for f in cd_res["findings"]})

            method_outputs: dict[str, dict[str, Any]] = {
                "compiler_and_syntax_gate": {
                    "alerted": bool(comp_errs),
                    "flaggedFiles": comp_errs,
                },
                "direct_call_graph_1hop": {
                    "alerted": bool(call_flagged),
                    "flaggedFiles": call_flagged,
                },
                "naive_import_1hop_guard": {
                    "alerted": bool(imp_flagged),
                    "flaggedFiles": imp_flagged,
                },
                "cotouch_check_diff": {
                    "alerted": not cd_res["clean"],
                    "highCount": cd_res["highCount"],
                    "mediumCount": cd_res["mediumCount"],
                    "codes": cotouch_codes,
                    "flaggedFiles": cotouch_flagged,
                },
            }
            if cbm_call_adj is not None:
                method_outputs["codebase_memory_mcp_calls_1hop"] = {
                    "alerted": bool(cbm_flagged),
                    "flaggedFiles": cbm_flagged,
                }
                method_outputs["codebase_memory_mcp_full_graph_1hop"] = {
                    "alerted": bool(cbm_full_flagged),
                    "flaggedFiles": cbm_full_flagged,
                }

            is_fault = sc["kind"] == "fault"
            exp_missing = sc.get("expectedMissingFile", "")
            for m, out in method_outputs.items():
                exact_hit = bool(exp_missing and exp_missing in out["flaggedFiles"])
                out["matchedExpectedMissingFile"] = exact_hit if is_fault else None
                if is_fault:
                    if exact_hit:
                        stats[m]["tp"] += 1
                        stats[m]["exactTargetHits"] += 1
                    else:
                        stats[m]["fn"] += 1
                else:
                    if out["alerted"]:
                        stats[m]["fp"] += 1
                    else:
                        stats[m]["tn"] += 1

            per_case.append({
                "id": sc["id"],
                "kind": sc["kind"],
                "title": sc["title"],
                "titleZh": sc["titleZh"],
                "editedFiles": sorted(edited_set),
                "expectedCode": sc.get("expectedCode"),
                "expectedMissingFile": exp_missing or None,
                "results": method_outputs,
            })

        total_faults = sum(1 for s in SCENARIOS if s["kind"] == "fault")
        total_clean = sum(1 for s in SCENARIOS if s["kind"] == "clean")
        summary: dict[str, Any] = {}
        for m in methods:
            st = stats[m]
            rec = st["tp"] / total_faults if total_faults else 0.0
            far = st["fp"] / total_clean if total_clean else 0.0
            prec = st["tp"] / (st["tp"] + st["fp"]) if (st["tp"] + st["fp"]) else 0.0
            f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
            summary[m] = {
                "faultsCaught": st["tp"],
                "faultsTotal": total_faults,
                "detectionRate": round(rec, 4),
                "falseAlarms": st["fp"],
                "cleanEditsTotal": total_clean,
                "falseAlarmRate": round(far, 4),
                "precision": round(prec, 4),
                "f1": round(f1, 4),
            }

        out_report: dict[str, Any] = {
            "benchmarkSchemaVersion": 1,
            "cotouchVersion": __version__,
            "elapsedSec": round(time.perf_counter() - t0, 3),
            "totalFaultScenarios": total_faults,
            "totalCleanNegativeControls": total_clean,
        }
        if cbm_meta is not None:
            out_report["codebaseMemoryMcp"] = cbm_meta
        out_report["summary"] = summary
        out_report["scenarios"] = per_case
        return out_report
    finally:
        _rmtree(tmp_root)


def main() -> int:
    ap = argparse.ArgumentParser(description="Run reproducible cross-layer omission & false-alarm benchmark.")
    ap.add_argument("--with-codebase-memory", action="store_true", help="Also run codebase-memory-mcp 0.12.1 over MCP stdio")
    ap.add_argument("--out", default="", help="Optional JSON output path")
    args = ap.parse_args()

    report = run_omission_suite(with_cbm=args.with_codebase_memory)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        f"Cross-Layer Omission Benchmark (v{report['cotouchVersion']}, {report['elapsedSec']}s) — "
        f"{report['totalFaultScenarios']} faults + {report['totalCleanNegativeControls']} clean controls:"
    )
    for m, s in report["summary"].items():
        print(
            f"  {m:36s} | Caught: {s['faultsCaught']:2d}/{s['faultsTotal']} ({s['detectionRate']*100:5.1f}%) "
            f"| False Alarms: {s['falseAlarms']}/{s['cleanEditsTotal']} ({s['falseAlarmRate']*100:5.1f}%) "
            f"| F1: {s['f1']:.4f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
