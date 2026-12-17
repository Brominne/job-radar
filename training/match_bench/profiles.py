"""Synthetic Singapore tech candidate profiles for the matching benchmark."""
from __future__ import annotations

PROFILES = [
    {
        "profile_id": "p1_backend_senior",
        "label": "资深后端/分布式 (SG PR, L3)",
        "job_family": "software-engineer",
        "track": "ic",
        "std_level": 3,
        "years_exp": 5.5,
        "degree": "bachelor",
        "work_auth": "SG PR",
        "summary": (
            "5.5 years backend and distributed systems engineering in Singapore fintech/payments. "
            "Designed high-throughput Go and Java microservices handling 20k+ RPS, Kafka event pipelines, "
            "PostgreSQL/Redis tuning, and AWS/Kubernetes production operations. No direct people management."
        ),
        "skills": [
            {"name": "Go", "years": 4.0, "depth": "deep"},
            {"name": "Java", "years": 4.0, "depth": "deep"},
            {"name": "Python", "years": 3.0, "depth": "solid"},
            {"name": "PostgreSQL", "years": 5.0, "depth": "deep"},
            {"name": "Redis", "years": 4.0, "depth": "solid"},
            {"name": "Kafka", "years": 3.5, "depth": "deep"},
            {"name": "Kubernetes / Docker", "years": 3.0, "depth": "solid"},
            {"name": "AWS", "years": 4.0, "depth": "solid"},
            {"name": "gRPC / Microservices", "years": 4.0, "depth": "deep"},
        ],
        "domains": ["Payments / Fintech", "High-throughput Backend", "Distributed Systems"],
        "preferences": {
            "target_country": "SG",
            "target_families": ["software-engineer"],
            "target_levels": [3, 4],
            "accept_management": False,
            "accept_intern": False,
            "work_auth_note": "Singapore Permanent Resident; no EP sponsorship needed.",
        },
        "match_keywords": [
            r"\bgolang\b|\bgo\b",
            r"\bjava\b",
            r"\bpython\b",
            r"\bpostgres(?:ql)?\b",
            r"\bredis\b",
            r"\bkafka\b",
            r"\bkubernetes\b|\bk8s\b",
            r"\baws\b",
            r"\bgrpc\b|\bmicroservices?\b",
            r"\bdistributed\s+systems?\b",
            r"\bbackend\b|\bback-end\b",
            r"\bpayment(?:s)?\b|\bfintech\b",
        ],
    },
    {
        "profile_id": "p2_ml_mid",
        "label": "中级 ML/LLM 应用 (需 EP, L2)",
        "job_family": "software-engineer",
        "track": "ic",
        "std_level": 2,
        "years_exp": 3.0,
        "degree": "master",
        "work_auth": "Needs EP",
        "summary": (
            "Master's in Computer Science with 3 years applied ML/LLM engineering experience. "
            "Built PyTorch training and evaluation pipelines, LoRA fine-tuning, RAG systems with HuggingFace "
            "and vLLM inference serving, plus FastAPI microservices on Docker/Linux."
        ),
        "skills": [
            {"name": "Python", "years": 5.0, "depth": "deep"},
            {"name": "PyTorch", "years": 3.5, "depth": "deep"},
            {"name": "HuggingFace Transformers", "years": 2.5, "depth": "deep"},
            {"name": "LLM Fine-tuning / LoRA / RAG", "years": 2.0, "depth": "solid"},
            {"name": "vLLM / Inference Serving", "years": 1.5, "depth": "solid"},
            {"name": "FastAPI", "years": 2.0, "depth": "solid"},
            {"name": "SQL / Spark", "years": 2.0, "depth": "basic"},
            {"name": "Docker / Linux", "years": 3.0, "depth": "solid"},
        ],
        "domains": ["NLP / LLM Applications", "Recommendation / Search Ranking", "Applied ML"],
        "preferences": {
            "target_country": "SG",
            "target_families": ["software-engineer", "data-scientist"],
            "target_levels": [2, 3],
            "accept_management": False,
            "accept_intern": False,
            "work_auth_note": "Foreign national requiring Singapore Employment Pass (EP) sponsorship.",
        },
        "match_keywords": [
            r"\bpytorch\b|\btensorflow\b",
            r"\bllm\b|\blarge\s+language\s+model",
            r"\bnlp\b|\bnatural\s+language\b",
            r"\bhugging\s?face\b|\btransformers?\b",
            r"\brag\b|\bretrieval[- ]augmented\b",
            r"\bfine[- ]?tun|\blora\b",
            r"\bvllm\b|\binference\b",
            r"\bmachine\s+learning\b|\bdeep\s+learning\b",
            r"\brecommendation\b|\branking\b|\bsearch\b",
            r"\bmlops\b|\bml\s+engineer",
        ],
    },
    {
        "profile_id": "p3_fullstack_lead",
        "label": "前端偏重全栈/Lead (公民, L4)",
        "job_family": "software-engineer",
        "track": "ic",
        "std_level": 4,
        "years_exp": 8.0,
        "degree": "bachelor",
        "work_auth": "SG Citizen",
        "summary": (
            "8 years building complex SaaS and consumer web platforms in Singapore. Deep expertise in TypeScript, "
            "React, Next.js, Node.js, GraphQL/REST APIs, design systems, and PostgreSQL/AWS CI-CD. "
            "Spent last 2 years as Tech Lead guiding a 4-engineer web squad (architecture + hands-on coding)."
        ),
        "skills": [
            {"name": "TypeScript", "years": 6.0, "depth": "deep"},
            {"name": "React / Next.js", "years": 6.0, "depth": "deep"},
            {"name": "Node.js", "years": 5.0, "depth": "deep"},
            {"name": "GraphQL / REST", "years": 5.0, "depth": "deep"},
            {"name": "HTML / CSS / Design Systems", "years": 7.0, "depth": "deep"},
            {"name": "PostgreSQL", "years": 4.0, "depth": "solid"},
            {"name": "AWS / CI-CD", "years": 4.0, "depth": "solid"},
            {"name": "Tech Lead (4-person squad)", "years": 2.0, "depth": "solid"},
        ],
        "domains": ["Web Platform", "SaaS / Consumer Product Engineering", "Developer Experience"],
        "preferences": {
            "target_country": "SG",
            "target_families": ["software-engineer"],
            "target_levels": [3, 4, 5],
            "accept_management": False,
            "accept_intern": False,
            "work_auth_note": "Singapore Citizen; eligible for roles requiring citizenship or clearance.",
        },
        "match_keywords": [
            r"\btypescript\b",
            r"\breact(?:\.?js)?\b|\bnext\.?js\b",
            r"\bnode(?:\.?js)?\b",
            r"\bfrontend\b|\bfront-end\b",
            r"\bfull[- ]?stack\b",
            r"\bgraphql\b",
            r"\bjavascript\b",
            r"\bcss\b|\bdesign\s+system",
            r"\bweb\s+platform\b|\bweb\s+application",
            r"\bui\b|\bux\b",
        ],
    },
]

PROFILE_MAP = {p["profile_id"]: p for p in PROFILES}


def profile_for_llm(profile: dict) -> dict:
    """Strip benchmark-internal keys before sending a profile to an LLM."""
    drop = {"match_keywords", "label"}
    return {k: v for k, v in profile.items() if k not in drop}
