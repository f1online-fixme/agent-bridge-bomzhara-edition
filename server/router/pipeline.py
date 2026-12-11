"""Фасад: raw от модели → план (цели, rewritten, tier, action, issues)."""
from __future__ import annotations

import re

from server.router import validate as V
from server.router.policy import Decision, PolicyEngine
from server.router.secrets import SecretError, SecretVault
from server.router.targets import (ConfigError, TargetRegistry, UnknownSelector,
                                   parse_raw, rewrite)

# Только командная позиция: `ls ~/.ssh` — это путь, а не raw ssh.
_RAW_REMOTE_RE = re.compile(
    r"(?:^|[\s;&|(])(?:ssh|scp|sftp|plink)\b", re.I)


class PlanItem:
    def __init__(self, target_name: str, rewritten: str, dec: Decision,
                 command: str | None = None, target=None):
        self.target_name, self.rewritten = target_name, rewritten
        self.tier, self.action, self.rule = dec.tier, dec.action, dec.rule
        # Для WinRM: rewrite() кодирует команду в base64, поэтому при
        # исполнении её нужно пересобрать после подстановки секретов.
        self.command = command
        self.target = target


class Plan:
    def __init__(self, raw: str, selector: str, command: str):
        self.raw, self.selector, self.command = raw, selector, command
        self.items: list[PlanItem] = []
        self.issues: list = []
        self.notes: list[str] = []


class Pipeline:
    def __init__(self, registry: TargetRegistry, policy: PolicyEngine,
                 vault: SecretVault):
        self.registry, self.policy = registry, policy
        self.vault = vault

    def plan(self, raw: str) -> Plan:
        selector, command = parse_raw(raw)
        plan = Plan(raw, selector, command)

        if selector == "file" or command.startswith("@file "):
            plan.issues.append(V.Issue("data_block", "@file-блоки данных — доставка в этапе 3"))
            return plan

        try:
            targets = self.registry.resolve(selector)
        except UnknownSelector:
            plan.issues.append(V.Issue("unknown_target", f"неизвестная цель @{selector}"))
            return plan

        plan.issues.extend(V.validate(command))

        # проверяем плейсхолдеры заранее: неизвестный алиас = опечатка модели
        try:
            self.vault.check(command)
        except SecretError as e:
            plan.issues.append(V.Issue("secret_alias", str(e)))

        # raw ssh/scp мимо алиасов (обход реестра, literal IP) — всегда строго
        raw_remote = selector == "local" and bool(_RAW_REMOTE_RE.search(command))


        for t in targets:
            try:
                rw = rewrite(t, command)
            except ConfigError as e:
                plan.issues.append(V.Issue("target_syntax", f"@{t.name}: {e}"))
                continue
            # tier — семантика САМОЙ команды (read_only-паттерны заякорены на ^,
            # ssh-обёртка rewritten сломала бы их); скоуп цели влияет на action
            dec = self.policy.classify(t, command)
            if raw_remote:
                dec = Decision(dec.tier, "confirm_id", "raw_remote(обход реестра целей)")
            # редирект '>' вне кавычек поднимает read_only до reversible
            if dec.tier == "read_only" and V.has_unquoted_redirect(command):
                dec = Decision("reversible", "confirm" if dec.action == "auto" else dec.action,
                               "redirect:write")
            plan.items.append(PlanItem(t.name, rw, dec,
                                       command=command, target=t))
        return plan