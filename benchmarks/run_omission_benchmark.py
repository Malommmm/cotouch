#!/usr/bin/env python3
"""Reproducible Cross-Layer Omission & False-Alarm Benchmark (`Benchmark Schema v2`, native Rust CLI).

Evaluates post-edit cross-layer omission detection using the compiled native Rust `cotouch`
binary (`COTOUCH_BIN` -> `target/release/cotouch(.exe)` -> `cotouch` on `PATH`) with zero
Python `engine/` imports across:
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
  2. `direct_call_graph_1hop`: Alerts if a modified file's direct 1-hop method-call neighbor file was untouched.
  3. `naive_import_1hop_guard`: Alerts if any 1-hop static `import` neighbor of an edited file was untouched.
  4. `cotouch_check`: Native Rust `cotouch check --json` (Zero-Doc Mode, 0 hand-written markdown docs).
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
from typing import Any
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[1]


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
        "expectedCode": "FE_ORPHAN_API",
        "legacyExpectedCode": "FRONTEND_API_CONTRACT_UNSYNCED",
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


def _resolve_cotouch_bin() -> tuple[str, str]:
    env_bin = os.environ.get("COTOUCH_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return str(p.resolve()), "COTOUCH_BIN"
        raise FileNotFoundError(f"COTOUCH_BIN does not exist: {env_bin}")
    exe_name = "cotouch.exe" if os.name == "nt" else "cotouch"
    rel = REPO_ROOT / "target" / "release" / exe_name
    if rel.is_file():
        return str(rel.resolve()), f"target/release/{exe_name}"
    found = shutil.which("cotouch")
    if found:
        return found, "PATH:cotouch"
    raise FileNotFoundError(f"Native cotouch binary not found; build {rel} or set COTOUCH_BIN.")


def _binary_info(bin_path: str, source_label: str) -> dict[str, str]:
    h = hashlib.sha256()
    with open(bin_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    ver_res = subprocess.run(
        [bin_path, "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    ver_line = ver_res.stdout.strip()
    m = re.search(r"(\d+\.\d+\.\d+)", ver_line)
    return {
        "source": source_label,
        "version": m.group(1) if m else ver_line,
        "sha256": h.hexdigest(),
    }


def _rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(
            path,
            onerror=lambda fn, p, _: (os.chmod(p, stat.S_IWRITE), fn(p)),
        )


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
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
    files: dict[str, str],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Derive 1-hop static language `import` neighbors and direct method-call neighbors without engine imports."""
    import_adj: dict[str, set[str]] = collections.defaultdict(set)
    call_adj: dict[str, set[str]] = collections.defaultdict(set)

    java_fqn_to_file: dict[str, str] = {}
    java_pkg_by_file: dict[str, str] = {}
    java_simple_by_pkg: dict[tuple[str, str], str] = {}
    for rel, src in files.items():
        if not rel.endswith(".java"):
            continue
        pkg_m = re.search(r"^\s*package\s+([\w.]+)\s*;", src, re.M)
        pkg = pkg_m.group(1) if pkg_m else ""
        cls = Path(rel).stem
        java_pkg_by_file[rel] = pkg
        fqn = f"{pkg}.{cls}" if pkg else cls
        java_fqn_to_file[fqn] = rel
        java_simple_by_pkg[(pkg, cls)] = rel

    for rel, src in files.items():
        if rel.endswith(".java"):
            pkg = java_pkg_by_file[rel]
            imported_files: dict[str, str] = {}
            for imp in re.findall(r"^\s*import\s+([\w.]+)\s*;", src, re.M):
                tgt = java_fqn_to_file.get(imp)
                if tgt and tgt != rel:
                    import_adj[rel].add(tgt)
                    import_adj[tgt].add(rel)
                    imported_files[Path(tgt).stem] = tgt
            # Same-package type references count as static dependencies in Java
            for (spkg, scls), tgt in java_simple_by_pkg.items():
                if spkg == pkg and tgt != rel and re.search(rf"\b{re.escape(scls)}\b", src):
                    import_adj[rel].add(tgt)
                    import_adj[tgt].add(rel)
                    imported_files[scls] = tgt
            # Direct method calls on injected/field collaborator instances
            for field_type, field_name in re.findall(
                r"\bprivate\s+final\s+(\w+)\s+(\w+)\s*;", src
            ):
                tgt = imported_files.get(field_type)
                if tgt and tgt != rel and re.search(rf"\b{re.escape(field_name)}\.\w+\s*\(", src):
                    call_adj[rel].add(tgt)
                    call_adj[tgt].add(rel)
        elif rel.endswith((".ts", ".vue")):
            base_dir = Path(rel).parent
            for spec in re.findall(r"import\s+(?:[^'\"]+)\s+from\s+['\"](\.[^'\"]+)['\"]", src):
                cand_base = Path(os.path.normpath(str(base_dir / spec)))
                resolved = None
                for ext in ("", ".ts", ".tsx", ".vue", ".js"):
                    p = (cand_base.as_posix() + ext).lstrip("./")
                    if p in files:
                        resolved = p
                        break
                if resolved and resolved != rel:
                    import_adj[rel].add(resolved)
                    import_adj[resolved].add(rel)
            # Direct imported function calls (`fn(...)`)
            for names_raw, spec in re.findall(
                r"import\s+\{([^}]+)\}\s+from\s+['\"](\.[^'\"]+)['\"]", src
            ):
                cand_base = Path(os.path.normpath(str(base_dir / spec)))
                resolved = None
                for ext in ("", ".ts", ".tsx", ".vue", ".js"):
                    p = (cand_base.as_posix() + ext).lstrip("./")
                    if p in files:
                        resolved = p
                        break
                if not resolved or resolved == rel:
                    continue
                for nm in names_raw.split(","):
                    sym = nm.strip().split(" as ")[-1].strip()
                    if sym and re.search(rf"\b{re.escape(sym)}\s*\(", src):
                        call_adj[rel].add(resolved)
                        call_adj[resolved].add(rel)
    return import_adj, call_adj


def _run_native_check(bin_path: str, repo: Path) -> tuple[int, dict[str, Any], float]:
    t0 = time.perf_counter()
    res = subprocess.run(
        [bin_path, "--root", str(repo), "check", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if res.returncode not in (0, 1):
        raise RuntimeError(f"cotouch check failed ({res.returncode}): {res.stderr.strip()}")
    return res.returncode, json.loads(res.stdout), elapsed_ms


def run_omission_suite(bin_path: str, bin_meta: dict[str, str]) -> dict[str, Any]:
    t0 = time.perf_counter()
    tmp_root = Path(tempfile.mkdtemp(prefix="cotouch_omission_bench_"))
    try:
        for rel, content in BASELINE_FILES.items():
            fp = tmp_root / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8", newline="\n")

        _git(tmp_root, "init", "-q")
        _git(tmp_root, "config", "user.email", "bench@example.com")
        _git(tmp_root, "config", "user.name", "Benchmark")
        _git(tmp_root, "add", "-A")
        _git(tmp_root, "commit", "-qm", "baseline")

        # Warm the SQLite index on baseline once before timing per-scenario diff checks
        _run_native_check(bin_path, tmp_root)

        import_adj, static_call_adj = _build_static_import_and_call_neighbors(BASELINE_FILES)
        methods = [
            "compiler_and_syntax_gate",
            "direct_call_graph_1hop",
            "naive_import_1hop_guard",
            "cotouch_check",
        ]
        per_case: list[dict[str, Any]] = []
        stats: dict[str, dict[str, int]] = {
            m: {"tp": 0, "fn": 0, "fp": 0, "tn": 0, "exactTargetHits": 0, "exactCodeHits": 0}
            for m in methods
        }
        check_latencies_ms: list[float] = []

        for sc in SCENARIOS:
            _git(tmp_root, "reset", "--hard", "-q", "HEAD")
            _git(tmp_root, "clean", "-fdq")

            edited_set = set(sc["edits"].keys())
            for rel, new_content in sc["edits"].items():
                fp = tmp_root / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(new_content, encoding="utf-8", newline="\n")

            comp_errs = _check_compiler_and_syntax(tmp_root, sorted(edited_set))
            call_flagged = sorted({
                nbr for f in edited_set for nbr in static_call_adj.get(f, ()) if nbr not in edited_set
            })
            imp_flagged = sorted({
                nbr for f in edited_set for nbr in import_adj.get(f, ()) if nbr not in edited_set
            })

            _rc, cd_res, chk_ms = _run_native_check(bin_path, tmp_root)
            check_latencies_ms.append(chk_ms)
            findings = cd_res.get("findings") or []
            cotouch_flagged = sorted({f["target_file"] for f in findings})
            cotouch_codes = sorted({f["code"] for f in findings})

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
                "cotouch_check": {
                    "alerted": bool(findings),
                    "highCount": int(cd_res.get("high_count", 0)),
                    "mediumCount": int(cd_res.get("medium_count", 0)),
                    "codes": cotouch_codes,
                    "flaggedFiles": cotouch_flagged,
                    "latencyMs": round(chk_ms, 2),
                },
            }

            is_fault = sc["kind"] == "fault"
            exp_missing = sc.get("expectedMissingFile", "")
            exp_code = sc.get("expectedCode", "")
            for m, out in method_outputs.items():
                exact_hit = bool(exp_missing and exp_missing in out["flaggedFiles"])
                code_hit = bool(m == "cotouch_check" and exp_code and exp_code in out.get("codes", []))
                out["matchedExpectedMissingFile"] = exact_hit if is_fault else None
                if m == "cotouch_check":
                    out["matchedExpectedCode"] = code_hit if is_fault else None
                if is_fault:
                    if exact_hit and (m != "cotouch_check" or code_hit):
                        stats[m]["tp"] += 1
                        stats[m]["exactTargetHits"] += 1
                        if code_hit:
                            stats[m]["exactCodeHits"] += 1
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
                "expectedCode": exp_code or None,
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

        avg_ms = sum(check_latencies_ms) / len(check_latencies_ms) if check_latencies_ms else 0.0
        return {
            "benchmarkSchemaVersion": 2,
            "engine": "native-rust",
            "cotouchVersion": bin_meta["version"],
            "binarySha256": bin_meta["sha256"],
            "binarySource": bin_meta["source"],
            "elapsedSec": round(time.perf_counter() - t0, 3),
            "avgCheckCliMs": round(avg_ms, 2),
            "maxCheckCliMs": round(max(check_latencies_ms, default=0.0), 2),
            "totalFaultScenarios": total_faults,
            "totalCleanNegativeControls": total_clean,
            "summary": summary,
            "scenarios": per_case,
        }
    finally:
        _rmtree(tmp_root)


def main() -> int:
    ap = argparse.ArgumentParser(description="Run reproducible native-Rust cross-layer omission & false-alarm benchmark.")
    ap.add_argument("--out", default="", help="Optional JSON output path")
    args = ap.parse_args()

    bin_path, source_label = _resolve_cotouch_bin()
    bin_meta = _binary_info(bin_path, source_label)
    report = run_omission_suite(bin_path, bin_meta)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    print(
        f"Cross-Layer Omission Benchmark (v{report['cotouchVersion']} native-rust, {report['elapsedSec']}s, "
        f"avg check {report['avgCheckCliMs']}ms) — "
        f"{report['totalFaultScenarios']} faults + {report['totalCleanNegativeControls']} clean controls:"
    )
    for m, s in report["summary"].items():
        print(
            f"  {m:28s} | Caught: {s['faultsCaught']:2d}/{s['faultsTotal']} ({s['detectionRate']*100:5.1f}%) "
            f"| False Alarms: {s['falseAlarms']}/{s['cleanEditsTotal']} ({s['falseAlarmRate']*100:5.1f}%) "
            f"| F1: {s['f1']:.4f}"
        )

    ct = report["summary"]["cotouch_check"]
    passed = (
        ct["faultsCaught"] == ct["faultsTotal"]
        and ct["falseAlarms"] == 0
        and ct["f1"] == 1.0
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
