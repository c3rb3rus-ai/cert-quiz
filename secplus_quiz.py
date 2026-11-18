#!/usr/bin/env python3
"""
secplus_quiz.py - private CompTIA Security+ SY0-701 quiz partner on local LLMs.

Talks to OpenAI-compatible llama-server endpoints on the LAN. Uses the same
environment variables as jsaiOS (`python -m jsai.chat --provider NAME`):

    JSAI_<NAME>_URL        e.g. http://<host>:8080   (with or without /v1)
    JSAI_<NAME>_API_KEY    llama-server API key (never pass keys as CLI args)
    JSAI_<NAME>_MODEL      optional model id/alias (llama-server ignores it)

Standard library only. Python 3.10+.

Typical use:
    python3 secplus_quiz.py                         # 10 questions, exam-weighted, X3 writes, desktop checks
    python3 secplus_quiz.py --mode weak -n 15       # hammer your weakest objectives
    python3 secplus_quiz.py --objective 4.6 -n 5    # drill one objective
    python3 secplus_quiz.py --review 10             # re-ask questions you missed (no model needed)
    python3 secplus_quiz.py --stats                 # accuracy by domain/objective + readiness
    python3 secplus_quiz.py --check                 # test connectivity to both models
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import re
import sys
import textwrap
import threading
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

VERSION = "1.0.0"

# --------------------------------------------------------------------------
# SY0-701 exam objectives (checked against CompTIA's SY0-701 Exam Objectives
# document, 2026-11-18).
# Domain weights are the published exam percentages.
# --------------------------------------------------------------------------
DOMAINS = {
    "1": ("General Security Concepts", 12),
    "2": ("Threats, Vulnerabilities, and Mitigations", 22),
    "3": ("Security Architecture", 18),
    "4": ("Security Operations", 28),
    "5": ("Security Program Management and Oversight", 20),
}

OBJECTIVES = {
    "1.1": "Compare and contrast various types of security controls.",
    "1.2": "Summarize fundamental security concepts.",
    "1.3": "Explain the importance of change management processes and the impact to security.",
    "1.4": "Explain the importance of using appropriate cryptographic solutions.",
    "2.1": "Compare and contrast common threat actors and motivations.",
    "2.2": "Explain common threat vectors and attack surfaces.",
    "2.3": "Explain various types of vulnerabilities.",
    "2.4": "Given a scenario, analyze indicators of malicious activity.",
    "2.5": "Explain the purpose of mitigation techniques used to secure the enterprise.",
    "3.1": "Compare and contrast security implications of different architecture models.",
    "3.2": "Given a scenario, apply security principles to secure enterprise infrastructure.",
    "3.3": "Compare and contrast concepts and strategies to protect data.",
    "3.4": "Explain the importance of resilience and recovery in security architecture.",
    "4.1": "Given a scenario, apply common security techniques to computing resources.",
    "4.2": "Explain the security implications of proper hardware, software, and data asset management.",
    "4.3": "Explain various activities associated with vulnerability management.",
    "4.4": "Explain security alerting and monitoring concepts and tools.",
    "4.5": "Given a scenario, modify enterprise capabilities to enhance security.",
    "4.6": "Given a scenario, implement and maintain identity and access management.",
    "4.7": "Explain the importance of automation and orchestration related to secure operations.",
    "4.8": "Explain appropriate incident response activities.",
    "4.9": "Given a scenario, use data sources to support an investigation.",
    "5.1": "Summarize elements of effective security governance.",
    "5.2": "Explain elements of the risk management process.",
    "5.3": "Explain the processes associated with third-party risk assessment and management.",
    "5.4": "Summarize elements of effective security compliance.",
    "5.5": "Explain types and purposes of audits and assessments.",
    "5.6": "Given a scenario, implement security awareness practices.",
}

# Official sub-topic bullets per objective (condensed). Each question targets one of these,
# least-asked first, so the quiz walks the whole syllabus instead of the model's favourites.
TOPICS = {
    "1.1": ["technical controls", "managerial controls", "operational controls", "physical controls",
            "preventive controls", "deterrent controls", "detective controls", "corrective controls",
            "compensating controls", "directive controls"],
    "1.2": ["CIA triad", "non-repudiation", "AAA (authenticating people and systems, authorization models)",
            "gap analysis", "Zero Trust control plane (adaptive identity, policy engine, policy administrator)",
            "Zero Trust data plane (implicit trust zones, subject/system, policy enforcement point)",
            "physical security (bollards, access control vestibule, fencing, guards, badges, lighting)",
            "sensors (infrared, pressure, microwave, ultrasonic)",
            "deception tech (honeypot, honeynet, honeyfile, honeytoken)"],
    "1.3": ["change approval process, ownership, stakeholders", "impact analysis and test results",
            "backout plan", "maintenance window", "standard operating procedures",
            "technical implications (allow/deny lists, restricted activities, downtime, restarts)",
            "legacy applications and dependencies", "documentation updates (diagrams, policies)",
            "version control"],
    "1.4": ["PKI public/private keys and key escrow",
            "encryption levels (full-disk, partition, file, volume, database, record)",
            "transport encryption", "symmetric vs asymmetric", "key exchange, algorithms, key length",
            "TPM", "HSM", "key management system", "secure enclave",
            "obfuscation (steganography, tokenization, data masking)", "hashing and salting",
            "digital signatures", "key stretching", "blockchain and open public ledger",
            "certificate authorities, root of trust, self-signed vs third-party", "CRL vs OCSP",
            "CSR generation", "wildcard certificates"],
    "2.1": ["nation-state", "unskilled attacker", "hacktivist", "insider threat", "organized crime",
            "shadow IT", "actor attributes (internal/external, resources, sophistication)",
            "motivations (exfiltration, espionage, disruption, blackmail, financial, political, revenge, war)"],
    "2.2": ["message-based vectors (email, SMS, IM)", "image-based and file-based vectors", "voice call",
            "removable devices", "vulnerable software (client-based vs agentless)",
            "unsupported systems and applications", "unsecure networks (wireless, wired, Bluetooth)",
            "open service ports", "default credentials", "supply chain (MSPs, vendors, suppliers)",
            "phishing, vishing, smishing", "misinformation/disinformation", "impersonation",
            "business email compromise", "pretexting", "watering hole", "brand impersonation",
            "typosquatting"],
    "2.3": ["memory injection", "buffer overflow", "race conditions (TOC/TOU)", "malicious update",
            "OS-based vulnerabilities", "SQL injection", "cross-site scripting",
            "hardware (firmware, end-of-life, legacy)", "virtualization (VM escape, resource reuse)",
            "cloud-specific vulnerabilities", "supply chain (service, hardware, software provider)",
            "cryptographic vulnerabilities", "misconfiguration", "mobile (side loading, jailbreaking)",
            "zero-day"],
    "2.4": ["ransomware", "trojan", "worm", "spyware", "bloatware", "virus", "keylogger", "logic bomb",
            "rootkit", "physical attacks (brute force, RFID cloning, environmental)",
            "DDoS (amplified, reflected)", "DNS attacks", "wireless attacks", "on-path attacks",
            "credential replay", "injection and buffer overflow attacks", "replay attacks",
            "privilege escalation", "forgery (CSRF/SSRF)", "directory traversal",
            "cryptographic attacks (downgrade, collision, birthday)", "password spraying vs brute force",
            "indicators (account lockout, concurrent sessions, blocked content, impossible travel)",
            "indicators (resource consumption/inaccessibility, out-of-cycle logging, missing logs)"],
    "2.5": ["segmentation", "access control lists and permissions", "application allow list",
            "isolation", "patching", "encryption", "monitoring", "least privilege",
            "configuration enforcement", "decommissioning",
            "hardening (endpoint protection, host firewall, HIPS)",
            "hardening (disabling ports/protocols, default passwords, removing software)"],
    "3.1": ["cloud responsibility matrix", "hybrid cloud and third-party vendors", "infrastructure as code",
            "serverless", "microservices", "air-gapped physical isolation", "logical segmentation",
            "software-defined networking", "on-premises, centralized vs decentralized",
            "containerization", "virtualization", "IoT", "ICS/SCADA", "RTOS", "embedded systems",
            "high availability", "architecture considerations (cost, resilience, patch availability, inability to patch, power, compute)"],
    "3.2": ["device placement and security zones", "attack surface and connectivity",
            "fail-open vs fail-closed", "active vs passive, inline vs tap/monitor", "jump server",
            "proxy server", "IDS/IPS", "load balancer", "sensors", "port security, 802.1X and EAP",
            "WAF", "UTM", "NGFW", "layer 4 vs layer 7 firewalls", "VPN and remote access",
            "tunneling, TLS, IPSec", "SD-WAN", "SASE", "selection of effective controls"],
    "3.3": ["data types (regulated, trade secret, IP, legal, financial)",
            "human- and non-human-readable data",
            "data classifications (sensitive, confidential, public, restricted, private, critical)",
            "data at rest, in transit, in use", "data sovereignty and geolocation",
            "geographic restrictions", "encryption vs hashing", "masking", "tokenization",
            "obfuscation", "segmentation", "permission restrictions"],
    "3.4": ["load balancing vs clustering", "hot, warm and cold sites", "geographic dispersion",
            "platform diversity", "multi-cloud", "continuity of operations",
            "capacity planning (people, technology, infrastructure)",
            "testing (tabletop, fail over, simulation, parallel processing)",
            "backups (onsite/offsite, frequency, encryption)", "snapshots, replication, journaling",
            "power (generators, UPS)"],
    "4.1": ["secure baselines (establish, deploy, maintain)",
            "hardening targets (mobile, workstations, switches, routers, servers, cloud)",
            "hardening ICS/SCADA, embedded, RTOS, IoT", "wireless site surveys and heat maps",
            "MDM", "BYOD vs COPE vs CYOD", "connection methods (cellular, Wi-Fi, Bluetooth)",
            "WPA3", "AAA/RADIUS", "cryptographic and authentication protocols", "input validation",
            "secure cookies", "static code analysis", "code signing", "sandboxing", "monitoring"],
    "4.2": ["acquisition/procurement", "assignment/accounting and ownership", "classification",
            "monitoring/asset tracking (inventory, enumeration)",
            "disposal (sanitization, destruction, certification)", "data retention"],
    "4.3": ["vulnerability scan", "static vs dynamic analysis", "package monitoring",
            "threat feeds (OSINT, proprietary, info-sharing orgs, dark web)", "penetration testing",
            "responsible disclosure and bug bounty", "system/process audit",
            "false positive vs false negative", "CVSS vs CVE", "vulnerability classification",
            "exposure factor and environmental variables", "industry impact and risk tolerance",
            "remediation (patching, insurance, segmentation, compensating controls)",
            "exceptions and exemptions", "validation (rescanning, audit, verification)", "reporting"],
    "4.4": ["monitoring systems, applications, infrastructure", "log aggregation", "alerting",
            "scanning, reporting, archiving", "quarantine", "alert tuning", "SCAP and benchmarks",
            "agents vs agentless", "SIEM", "antivirus", "DLP", "SNMP traps", "NetFlow",
            "vulnerability scanners"],
    "4.5": ["firewall rules, access lists, ports/protocols", "screened subnets",
            "IDS/IPS trends and signatures", "web filter (agent-based vs centralized proxy)",
            "URL scanning, content categorization, block rules, reputation", "Group Policy", "SELinux",
            "secure protocol, port and transport selection", "DNS filtering", "DMARC", "DKIM", "SPF",
            "email gateway", "file integrity monitoring", "DLP", "NAC", "EDR/XDR",
            "user behavior analytics"],
    "4.6": ["provisioning/de-provisioning accounts", "permission assignments", "identity proofing",
            "federation", "SSO with LDAP", "OAuth", "SAML", "interoperability and attestation",
            "mandatory access control", "discretionary access control", "role-based access control",
            "rule-based access control", "attribute-based access control", "time-of-day restrictions",
            "least privilege", "biometrics", "hard/soft tokens", "security keys",
            "MFA factors (know, have, are, somewhere you are)",
            "password best practices (length, complexity, reuse, expiration, age)",
            "password managers", "passwordless", "PAM: just-in-time permissions",
            "PAM: password vaulting", "PAM: ephemeral credentials"],
    "4.7": ["user and resource provisioning", "guard rails", "security groups",
            "ticket creation and escalation", "enabling/disabling services and access",
            "continuous integration and testing", "integrations and APIs",
            "benefits (efficiency, baselines, scaling, reaction time, workforce multiplier)",
            "drawbacks (complexity, cost, single point of failure, technical debt, supportability)"],
    "4.8": ["IR preparation", "detection and analysis", "containment", "eradication and recovery",
            "lessons learned", "training", "tabletop exercise vs simulation", "root cause analysis",
            "threat hunting", "legal hold", "chain of custody", "forensic acquisition and preservation",
            "forensic reporting", "e-discovery"],
    "4.9": ["OS-specific security logs", "firewall logs", "application logs", "endpoint logs",
            "IPS/IDS logs", "network logs", "metadata", "vulnerability scans as a data source",
            "automated reports and dashboards", "packet captures"],
    "5.1": ["guidelines", "acceptable use policy", "information security policies",
            "business continuity and disaster recovery policies", "incident response policy",
            "SDLC policy", "change management policy and procedure",
            "standards (password, access control, physical, encryption)",
            "procedures (onboarding/offboarding, playbooks)",
            "external considerations (regulatory, legal, industry, local to global)",
            "monitoring and revision", "governance structures (boards, committees, government, centralized/decentralized)",
            "data owners, controllers, processors, custodians/stewards"],
    "5.2": ["risk identification", "risk assessment types (ad hoc, recurring, one-time, continuous)",
            "qualitative vs quantitative analysis", "SLE, ALE, ARO calculations",
            "probability, likelihood, exposure factor, impact", "risk register and key risk indicators",
            "risk owners and risk threshold", "risk tolerance",
            "risk appetite (expansionary, conservative, neutral)",
            "risk strategies (transfer, accept, avoid, mitigate)", "risk exemption vs exception",
            "risk reporting", "business impact analysis: RTO vs RPO", "MTTR vs MTBF"],
    "5.3": ["vendor penetration testing", "right-to-audit clause", "evidence of internal audits",
            "independent assessments", "supply chain analysis", "due diligence", "conflict of interest",
            "SLA", "MOA vs MOU", "MSA", "work order/SOW", "NDA", "BPA", "vendor monitoring",
            "questionnaires", "rules of engagement"],
    "5.4": ["internal vs external compliance reporting",
            "consequences of non-compliance (fines, sanctions, reputation, license, contracts)",
            "due diligence vs due care", "attestation and acknowledgement", "compliance automation",
            "privacy legal implications (local, national, global)", "data subject",
            "controller vs processor", "data ownership", "data inventory and retention",
            "right to be forgotten"],
    "5.5": ["attestation", "internal audits (compliance, audit committee, self-assessment)",
            "external audits (regulatory, examinations, assessments, independent third-party)",
            "physical penetration testing", "offensive vs defensive vs integrated testing",
            "known, partially known, unknown environment", "passive vs active reconnaissance"],
    "5.6": ["phishing campaigns", "recognizing phishing", "responding to reported suspicious messages",
            "anomalous behavior (risky, unexpected, unintentional)", "policy/handbooks",
            "situational awareness", "insider threat training", "password management training",
            "removable media and cables", "social engineering training", "operational security",
            "hybrid/remote work", "reporting and monitoring (initial, recurring)",
            "awareness program development and execution"],
}

LETTERS = "ABCD"
WRAP = 88


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    d = Path(base) / "secplus-quiz"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


HISTORY = None  # set in main()


# --------------------------------------------------------------------------
# Model client
# --------------------------------------------------------------------------
class ProviderError(RuntimeError):
    pass


class Provider:
    def __init__(self, name: str, timeout: int = 300):
        self.name = name.lower()
        up = name.upper()
        url = os.environ.get(f"JSAI_{up}_URL", "").strip()
        if not url:
            raise ProviderError(
                f"JSAI_{up}_URL is not set. Example: export JSAI_{up}_URL=http://<host>:8080"
            )
        url = url.rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3]
        self.endpoint = url + "/v1/chat/completions"
        self.models_endpoint = url + "/v1/models"
        self.key = os.environ.get(f"JSAI_{up}_API_KEY", "").strip()
        key_file = os.environ.get(f"JSAI_{up}_API_KEY_FILE", "").strip()
        if not self.key and key_file:
            self.key = Path(key_file).expanduser().read_text().strip()
        self.model = os.environ.get(f"JSAI_{up}_MODEL", "local").strip() or "local"
        self.timeout = timeout

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def check(self) -> str:
        req = urllib.request.Request(self.models_endpoint, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise ProviderError(f"{self.name}: 401 Unauthorized - wrong or missing API key")
            raise ProviderError(f"{self.name}: HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"{self.name}: cannot reach {self.models_endpoint} ({e})")
        ids = [m.get("id", "?") for m in data.get("data", [])]
        return ", ".join(ids) or "(no models listed)"

    def chat(self, messages: list, temperature: float = 0.7, max_tokens: int = 4096,
             think: bool = True) -> str:
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            # Passed to the Jinja chat template. Qwen reads enable_thinking,
            # gpt-oss reads reasoning_effort; each ignores the other.
            "chat_template_kwargs": {
                "enable_thinking": think,
                "reasoning_effort": "medium" if think else "low",
            },
        }
        req = urllib.request.Request(
            self.endpoint, data=json.dumps(body).encode(), headers=self._headers(), method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code == 401:
                raise ProviderError(f"{self.name}: 401 Unauthorized - check JSAI_{self.name.upper()}_API_KEY")
            raise ProviderError(f"{self.name}: HTTP {e.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"{self.name}: request failed ({e})")
        try:
            content = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError):
            raise ProviderError(f"{self.name}: unexpected response shape")
        # Some templates leave reasoning inline.
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
        return content


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply (handles ```json fences and chatter)."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unterminated JSON object")


# --------------------------------------------------------------------------
# Question generation and independent verification
# --------------------------------------------------------------------------
GEN_SYSTEM = """You write practice questions for the CompTIA Security+ SY0-701 exam.
Rules:
- One question, exactly 4 options, exactly ONE best answer. CompTIA style: "BEST", "MOST likely",
  "FIRST" wording is allowed, but the best answer must be clearly defensible from SY0-701 material.
- Prefer short realistic scenarios (1-3 sentences) over pure definitions.
- Distractors must be real Security+ terms that are plausible but wrong for THIS scenario.
- Never use "all of the above", "none of the above", or options that differ only trivially.
- Use CompTIA SY0-701 terminology and definitions, not vendor-specific trivia.
- For each option, explain in one or two sentences why it is right or wrong.
Reply with ONLY a JSON object, no prose, in this shape:
{"objective": "<x.y>", "concept": "<the specific term or idea tested, 2-6 words>",
 "question": "<question text>",
 "options": [{"text": "...", "why": "..."}, {"text": "...", "why": "..."},
             {"text": "...", "why": "..."}, {"text": "...", "why": "..."}],
 "answer": <index 0-3 of the correct option>,
 "exam_tip": "<one-sentence memory hook or how to spot this on the exam>"}"""

VERIFY_SYSTEM = """You are a strict CompTIA Security+ SY0-701 subject-matter reviewer.
Answer the multiple-choice question yourself using SY0-701 definitions. Then judge whether the
question is fair: exactly one defensible best answer, no factual errors.
Reply with ONLY a JSON object:
{"answer": "<A|B|C|D>", "confidence": "<high|medium|low>",
 "flawed": <true|false>, "issue": "<empty, or one sentence on what is wrong>"}"""


def generate_question(gen: Provider, objective: str, topic: str, avoid: list[str],
                      difficulty: str, think: bool) -> dict:
    dom = DOMAINS[objective.split(".")[0]][0]
    avoid_txt = "; ".join(avoid[-15:]) if avoid else "none"
    user = (
        f"Domain {objective[0]}: {dom}\n"
        f"Objective {objective}: {OBJECTIVES[objective]}\n"
        f"Topic to test (from the official objective bullets): {topic}\n"
        f"Difficulty: {difficulty}\n"
        f"Recently asked concepts - use a different angle or scenario: {avoid_txt}\n"
        f"Write the question."
    )
    last_err = None
    for _ in range(3):
        raw = gen.chat([{"role": "system", "content": GEN_SYSTEM}, {"role": "user", "content": user}],
                       temperature=0.8, think=think)
        try:
            q = extract_json(raw)
            opts = q["options"]
            ans = int(q["answer"])
            if len(opts) != 4 or not 0 <= ans <= 3:
                raise ValueError("need 4 options and answer 0-3")
            for o in opts:
                if not str(o.get("text", "")).strip():
                    raise ValueError("empty option")
            # Shuffle locally: models put the right answer in the same slot far too often.
            order = list(range(4))
            random.shuffle(order)
            q["options"] = [opts[i] for i in order]
            q["answer"] = order.index(ans)
            q["objective"] = objective
            q["topic"] = topic
            q.setdefault("concept", "")
            q.setdefault("exam_tip", "")
            q["generator"] = gen.name
            return q
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            last_err = e
    raise ProviderError(f"{gen.name} did not return a usable question after 3 tries ({last_err})")


def verify_question(ver: Provider, q: dict) -> dict:
    text = q["question"] + "\n" + "\n".join(
        f"{LETTERS[i]}. {o['text']}" for i, o in enumerate(q["options"]))
    for _ in range(2):
        try:
            raw = ver.chat([{"role": "system", "content": VERIFY_SYSTEM},
                            {"role": "user", "content": text}],
                           temperature=0.1, max_tokens=2048, think=False)
            v = extract_json(raw)
            letter = str(v.get("answer", "")).strip().upper()[:1]
            return {
                "verifier": ver.name,
                "answer": LETTERS.index(letter) if letter in LETTERS else None,
                "confidence": v.get("confidence", "?"),
                "flawed": bool(v.get("flawed", False)),
                "issue": v.get("issue", "") or "",
            }
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        except ProviderError as e:
            return {"verifier": ver.name, "error": str(e)}
    return {"verifier": ver.name, "error": "unparseable verifier reply"}


def disputed(q: dict) -> bool:
    v = q.get("verify")
    if not v or "error" in v:
        return False
    return v["flawed"] or v["answer"] != q["answer"]


# --------------------------------------------------------------------------
# History and objective selection
# --------------------------------------------------------------------------
def load_history() -> list[dict]:
    if not HISTORY.exists():
        return []
    out = []
    for line in HISTORY.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def append_history(rec: dict) -> None:
    new = not HISTORY.exists()
    with HISTORY.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    if new:
        os.chmod(HISTORY, 0o600)


def objective_stats(hist: list[dict]) -> dict:
    s = defaultdict(lambda: [0, 0])  # objective -> [correct, total]
    for r in hist:
        if r.get("result") in ("correct", "wrong"):
            s[r["objective"]][1] += 1
            if r["result"] == "correct":
                s[r["objective"]][0] += 1
    return s


def pick_objectives(n: int, mode: str, domain: str | None, objective: str | None,
                    hist: list[dict]) -> list[str]:
    if objective:
        if objective not in OBJECTIVES:
            sys.exit(f"Unknown objective {objective}. Valid: {', '.join(OBJECTIVES)}")
        return [objective] * n
    pool = [o for o in OBJECTIVES if not domain or o.startswith(domain + ".")]
    if not pool:
        sys.exit(f"Unknown domain {domain}. Valid: 1-5")
    per_domain = defaultdict(int)
    for o in pool:
        per_domain[o[0]] += 1
    weights = []
    stats = objective_stats(hist)
    for o in pool:
        w = DOMAINS[o[0]][1] / per_domain[o[0]]  # exam weight spread across the domain's objectives
        if mode == "weak":
            c, t = stats.get(o, (0, 0))
            err = (t - c + 1) / (t + 2)  # Laplace-smoothed error rate; unseen objectives = 0.5
            w *= err ** 2 * 4
        weights.append(w)
    picks = random.choices(pool, weights=weights, k=n)
    return picks


# --------------------------------------------------------------------------
# Terminal UI
# --------------------------------------------------------------------------
def wrap(text: str, indent: str = "") -> str:
    return textwrap.fill(str(text), WRAP, initial_indent=indent, subsequent_indent=indent)


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def show_question(num: int, total: int, q: dict) -> None:
    print("\n" + "=" * WRAP)
    dom = q["objective"][0]
    print(f"Q{num}/{total}  [{q['objective']} | Domain {dom}: {DOMAINS[dom][0]}]")
    print("-" * WRAP)
    print(wrap(q["question"]))
    print()
    for i, o in enumerate(q["options"]):
        print(textwrap.fill(f"{LETTERS[i]}. {o['text']}", WRAP, subsequent_indent="   "))


def reveal(q: dict, choice: int | None) -> None:
    ans = q["answer"]
    print()
    if choice is None:
        print(f"Skipped. Answer: {LETTERS[ans]}")
    elif choice == ans:
        print(f"CORRECT ({LETTERS[ans]})")
    else:
        print(f"WRONG. You picked {LETTERS[choice]}, answer is {LETTERS[ans]}.")
    for i, o in enumerate(q["options"]):
        mark = "*" if i == ans else " "
        print(wrap(f"{mark}{LETTERS[i]}: {o.get('why', '')}", "  "))
    if q.get("exam_tip"):
        print(wrap(f"Tip: {q['exam_tip']}"))
    if q.get("topic"):
        print(wrap(f"Objective topic: {q['topic']}"))
    v = q.get("verify")
    if v and "error" in v:
        print(f"[verifier {v['verifier']} unavailable: {v['error']}]")
    elif v and disputed(q):
        vl = LETTERS[v["answer"]] if v["answer"] is not None else "?"
        print("!" * WRAP)
        print(wrap(f"DISPUTED: {v['verifier']} picked {vl} ({v['confidence']} confidence)."
                   f"{' Issue: ' + v['issue'] if v['issue'] else ''}"))
        print(wrap("Check this one against the official objectives or your study source before "
                   "trusting either model. Disputed questions are excluded from your stats."))
        print("!" * WRAP)


def follow_up(gen: Provider, q: dict, think: bool) -> None:
    """Let the user argue with or question the model about this item."""
    convo = [
        {"role": "system", "content": "You are a concise Security+ SY0-701 tutor. Answer in under "
         "150 words. If the user makes a good argument that the keyed answer is wrong, say so."},
        {"role": "user", "content": "Question: " + json.dumps(
            {k: q[k] for k in ("question", "options", "answer")})},
        {"role": "assistant", "content": "Understood. What would you like to know?"},
    ]
    while True:
        msg = ask("  ask> ")
        if not msg or msg.lower() in ("q", "n", "next", "done"):
            return
        convo.append({"role": "user", "content": msg})
        try:
            reply = gen.chat(convo, temperature=0.3, max_tokens=2048, think=think)
        except ProviderError as e:
            print(f"  [{e}]")
            return
        convo.append({"role": "assistant", "content": reply})
        print(wrap(reply, "  "))


def run_quiz(args, gen: Provider, ver: Provider | None) -> None:
    hist = load_history()
    objectives = pick_objectives(args.n, args.mode, args.domain, args.objective, hist)
    avoid = defaultdict(list)
    for r in hist[-300:]:
        if r.get("concept"):
            avoid[r["objective"]].append(r["concept"])
    think = not args.fast
    topic_count = defaultdict(int)
    for r in hist:
        if r.get("topic"):
            topic_count[(r["objective"], r["topic"])] += 1
    lock = threading.Lock()

    def next_topic(obj: str) -> str:
        with lock:
            ts = TOPICS[obj]
            low = min(topic_count[(obj, t)] for t in ts)
            t = random.choice([t for t in ts if topic_count[(obj, t)] == low])
            topic_count[(obj, t)] += 1
            return t

    def build(i: int, slot: dict) -> None:
        try:
            obj = objectives[i]
            q = generate_question(gen, obj, next_topic(obj), avoid[obj], args.difficulty, think)
            avoid[objectives[i]].append(q.get("concept", ""))
            if ver:
                q["verify"] = verify_question(ver, q)
            slot["q"] = q
        except ProviderError as e:
            slot["err"] = str(e)

    session = {"correct": 0, "wrong": 0, "skipped": 0, "disputed": 0}
    print(f"secplus_quiz {VERSION}: {args.n} questions, mode={args.mode}, writer={gen.name}, "
          f"checker={ver.name if ver else 'none'}")
    print("Answer with A-D. s = skip, q = quit. After each answer, type a follow-up question "
          "or press Enter for the next one.")
    print("Generating the first question...")

    slot = {}
    worker = threading.Thread(target=build, args=(0, slot), daemon=True)
    worker.start()
    for i in range(args.n):
        worker.join()
        if "err" in slot:
            print(f"\nERROR: {slot['err']}")
            break
        q = slot["q"]
        # Prefetch the next question while the user reads this one.
        slot = {}
        if i + 1 < args.n:
            worker = threading.Thread(target=build, args=(i + 1, slot), daemon=True)
            worker.start()

        show_question(i + 1, args.n, q)
        while True:
            a = ask("\nYour answer: ").upper()
            if a in ("Q", "QUIT"):
                summary(session)
                return
            if a in ("S", "SKIP") or (len(a) == 1 and a in LETTERS):
                break
            print("Type A, B, C, D, s or q.")
        choice = None if a in ("S", "SKIP") else LETTERS.index(a)
        reveal(q, choice)

        is_disp = disputed(q)
        if choice is None:
            result = "skipped"
        elif is_disp:
            result = "disputed"
        else:
            result = "correct" if choice == q["answer"] else "wrong"
        session[result] += 1
        append_history({
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
            "mode": args.mode, "objective": q["objective"], "topic": q.get("topic", ""),
            "concept": q.get("concept", ""), "result": result, "chosen": choice, "question": q,
        })
        follow_up(gen, q, think)
    summary(session)


def summary(s: dict) -> None:
    graded = s["correct"] + s["wrong"]
    pct = f"{100 * s['correct'] / graded:.0f}%" if graded else "n/a"
    print("\n" + "=" * WRAP)
    print(f"Session: {s['correct']}/{graded} correct ({pct}), {s['skipped']} skipped, "
          f"{s['disputed']} disputed (not scored).")
    print(f"History: {HISTORY}   Run --stats for the breakdown.")


def run_review(args) -> None:
    hist = load_history()
    # Missed questions not yet answered correctly in a later review.
    fixed = {r["question"]["question"] for r in hist
             if r.get("mode") == "review" and r.get("result") == "correct"}
    missed, seen = [], set()
    for r in reversed(hist):
        qt = r["question"]["question"]
        if r.get("result") == "wrong" and qt not in fixed and qt not in seen:
            missed.append(r["question"])
            seen.add(qt)
    if not missed:
        print("Nothing to review: no open missed questions.")
        return
    todo = missed[: args.review]
    session = {"correct": 0, "wrong": 0, "skipped": 0, "disputed": 0}
    for i, q in enumerate(todo):
        q = json.loads(json.dumps(q))
        order = list(range(4))
        random.shuffle(order)
        q["options"] = [q["options"][j] for j in order]
        q["answer"] = order.index(q["answer"])
        q.pop("verify", None)
        show_question(i + 1, len(todo), q)
        a = ""
        while not (len(a) == 1 and a in LETTERS + "SQ"):
            a = ask("\nYour answer: ").upper()[:1]
        if a == "Q":
            break
        choice = None if a == "S" else LETTERS.index(a)
        reveal(q, choice)
        result = "skipped" if choice is None else ("correct" if choice == q["answer"] else "wrong")
        session[result] += 1
        append_history({"ts": dt.datetime.now().isoformat(timespec="seconds"), "mode": "review",
                        "objective": q["objective"], "concept": q.get("concept", ""),
                        "result": result, "chosen": choice, "question": q})
    summary(session)


def run_stats() -> None:
    hist = load_history()
    st = objective_stats(hist)
    if not st:
        print("No graded answers yet.")
        return
    disp = sum(1 for r in hist if r.get("result") == "disputed")
    print(f"{'Obj':<5}{'Right':>6}{'Total':>6}{'Acc':>6}  Objective")
    weighted, wsum = 0.0, 0
    for d, (dname, dw) in DOMAINS.items():
        dc = dt_ = 0
        print(f"\nDomain {d}: {dname} ({dw}% of exam)")
        for o in (o for o in OBJECTIVES if o.startswith(d + ".")):
            c, t = st.get(o, (0, 0))
            dc += c
            dt_ += t
            acc = f"{100 * c / t:.0f}%" if t else "-"
            flag = "  <- weak" if t >= 3 and c / t < 0.75 else ("  <- untested" if t == 0 else "")
            print(f"{o:<5}{c:>6}{t:>6}{acc:>6}  {OBJECTIVES[o][:58]}{flag}")
        if dt_:
            print(f"      domain accuracy {100 * dc / dt_:.0f}% over {dt_} questions")
            weighted += dw * dc / dt_
            wsum += dw
    if wsum:
        print(f"\nExam-weighted accuracy (tested domains only): {weighted / wsum * 100:.0f}%")
        print("Target: 85%+ across ALL five domains with 20+ questions each before you trust it.")
        print("These questions are model-written and not calibrated to the real exam or its PBQs.")
    covered = {(r["objective"], r.get("topic")) for r in hist
               if r.get("result") in ("correct", "wrong") and r.get("topic")}
    total_topics = sum(len(v) for v in TOPICS.values())
    print(f"Syllabus coverage: {len(covered)}/{total_topics} official sub-topics seen at least once")
    print(f"Disputed questions excluded: {disp}")


def main() -> None:
    global HISTORY
    p = argparse.ArgumentParser(description="Security+ SY0-701 quiz partner on local LLMs.")
    p.add_argument("-n", type=int, default=10, help="number of questions (default 10)")
    p.add_argument("--mode", choices=["exam", "weak"], default="exam",
                   help="exam = weighted like the real exam; weak = favour your worst objectives")
    p.add_argument("--domain", help="limit to one domain, 1-5")
    p.add_argument("--objective", help="drill one objective, e.g. 4.6")
    p.add_argument("--difficulty", choices=["easy", "exam", "hard"], default="exam")
    p.add_argument("--provider", default="x3", help="model that writes questions (default x3)")
    p.add_argument("--verify", default="desktop",
                   help="second model that independently answers each question (default desktop); "
                        "'none' to skip")
    p.add_argument("--fast", action="store_true", help="turn off model thinking (faster, sloppier)")
    p.add_argument("--timeout", type=int, default=300, help="per-request timeout seconds")
    p.add_argument("--review", type=int, metavar="N", help="re-ask up to N questions you missed")
    p.add_argument("--stats", action="store_true", help="show accuracy by domain and objective")
    p.add_argument("--check", action="store_true", help="test connectivity to the models")
    p.add_argument("--objectives", action="store_true", help="list SY0-701 objectives")
    args = p.parse_args()

    HISTORY = data_dir() / "history.jsonl"

    if args.objectives:
        for o, t in OBJECTIVES.items():
            print(f"{o}  {t}")
        return
    if args.stats:
        run_stats()
        return
    if args.review:
        run_review(args)
        return

    try:
        gen = Provider(args.provider, args.timeout)
        ver = None if args.verify.lower() == "none" else Provider(args.verify, args.timeout)
    except (ProviderError, OSError) as e:
        sys.exit(f"Config error: {e}")
    if ver and ver.endpoint == gen.endpoint:
        print("Warning: writer and checker are the same model; the check is close to worthless.")

    if args.check:
        ok = True
        for prov in filter(None, (gen, ver)):
            try:
                print(f"{prov.name}: OK - models: {prov.check()}")
            except ProviderError as e:
                ok = False
                print(f"FAIL {e}")
        sys.exit(0 if ok else 1)

    try:
        run_quiz(args, gen, ver)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
