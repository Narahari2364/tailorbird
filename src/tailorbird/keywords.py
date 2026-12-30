"""Deterministic keyword extraction and matching against profile/skills.json.

No LLM is involved: a posting's technical keywords are found with regular
expressions over a fixed taxonomy (plus every skill in skills.json), variants
are folded into one canonical name, and the match percentages are computed
from those sets.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from tailorbird.config import SKILLS_PATH

# Default word boundaries: not preceded/followed by letters, digits, or symbols
# that would make it part of a longer name (C++ vs C, MySQL vs SQL, JavaScript vs Java).
_PRE = r"(?<![\w+#/.-])"
_POST = r"(?![\w+#-])"


def _alias(text: str) -> str:
    """Case-insensitive alias with flexible whitespace/hyphens."""
    esc = re.escape(text).replace(r"\ ", r"[\s-]+").replace(r"\-", r"[\s-]?")
    return f"(?i:{_PRE}{esc}{_POST})"


def _cs(text: str) -> str:
    """Case-sensitive alias (for short or ambiguous names like RAG, JS, S3)."""
    return f"{_PRE}{re.escape(text)}{_POST}"


# canonical name -> list of regex patterns. Aliases are listed as variants of
# the same skill, e.g. "Postgres" is PostgreSQL.
TAXONOMY: dict[str, list[str]] = {
    # ---- languages ----
    "Python": [_alias("Python")],
    "JavaScript": [_alias("JavaScript"), _cs("JS"), _alias("ECMAScript"), _cs("ES6")],
    "TypeScript": [_alias("TypeScript")],
    "SQL": [_cs("SQL"), _alias("T-SQL"), _alias("PL/SQL")],
    "Java": [r"(?i:(?<![\w+#/.-])Java(?![\w+#-]|\s*script))"],
    "C++": [r"(?i:(?<![\w+#/.-])C\+\+)", _alias("cpp")],
    "C": [r"(?<![\w+#/.-])C(?![\w+#-]|\s*-\s*level|\s*suite|\+\+)(?=\s*(?:,|/|\)|and\b|or\b|programming|language|\.|$))"],
    "C#": [r"(?i:(?<![\w+#/.-])C#)", _alias("C Sharp")],
    "R": [r"(?<![\w&/.'-])R(?![\w&/'-])(?=\s*(?:,|\)|and\b|or\b|programming|language|\.|$))"],
    "Kotlin": [_alias("Kotlin")],
    "Go": [_alias("Golang"), r"(?:(?<=, )|(?<=/)|(?<=\()|(?<=in ))Go(?=\s*(?:,|/|\)|and\b|or\b|$))"],
    "Rust": [_cs("Rust")],
    "Scala": [_alias("Scala")],
    "Ruby": [_alias("Ruby"), _alias("Ruby on Rails"), _alias("Rails")],
    "PHP": [_cs("PHP")],
    "Swift": [_cs("Swift")],
    "MATLAB": [_alias("MATLAB")],
    "HTML": [_alias("HTML"), _alias("HTML5")],
    "CSS": [_alias("CSS"), _alias("CSS3")],
    "Bash": [_alias("Bash"), _alias("shell scripting"), _alias("shell scripts")],
    "Embedded C": [_alias("Embedded C")],
    "Assembly": [_alias("assembly language"), _alias("x86 assembly"), _alias("ARM assembly")],
    ".NET": [r"(?i:(?<![\w])\.NET(?![\w]))", _alias("ASP.NET"), _alias("dotnet")],
    # ---- web / frameworks ----
    "React": [r"(?i:(?<![\w+#/.-])React(?:\.?js)?(?![\w+#-]|\s+native))"],
    "React Native": [_alias("React Native")],
    "Node.js": [_alias("Node.js"), _alias("NodeJS"), _alias("Node JS")],
    "Express": [_alias("Express.js"), _alias("ExpressJS"), r"(?i:node(?:\.?js)?\s*(?:/|,|and|\+)\s*)Express(?![\w-])", r"Express(?i:\s*(?:/|,|and|\+)\s*node)"],
    "FastAPI": [_alias("FastAPI")],
    "Flask": [_alias("Flask")],
    "Django": [_alias("Django")],
    "Spring Boot": [_alias("Spring Boot"), _alias("Spring Framework")],
    "Angular": [_alias("Angular"), _alias("AngularJS")],
    "Vue": [_alias("Vue"), _alias("Vue.js"), _alias("VueJS")],
    "Next.js": [_alias("Next.js"), _alias("NextJS")],
    "GraphQL": [_alias("GraphQL")],
    "gRPC": [_alias("gRPC")],
    "REST APIs": [_alias("REST"), _alias("RESTful"), _alias("REST API"), _alias("REST APIs"),
                  _alias("RESTful APIs"), _alias("RESTful Architecture"), _alias("RESTful services")],
    "JWT": [_cs("JWT"), _alias("JSON Web Token"), _alias("JSON Web Tokens")],
    "PWA": [_cs("PWA"), _alias("progressive web app"), _alias("progressive web apps")],
    "Microservices": [_alias("microservices"), _alias("microservice")],
    # ---- data stores ----
    "PostgreSQL": [_alias("PostgreSQL"), _alias("Postgres"), _alias("psql")],
    "MySQL": [_alias("MySQL")],
    "MongoDB": [_alias("MongoDB"), _alias("Mongo")],
    "SQLAlchemy": [_alias("SQLAlchemy"), _alias("SQL Alchemy")],
    "Firebase": [_alias("Firebase"), _alias("Firestore")],
    "Redis": [_alias("Redis")],
    "Oracle": [_alias("Oracle DB"), _alias("Oracle Database"), _alias("Oracle SQL"), _alias("PL/SQL")],
    "NoSQL": [_alias("NoSQL")],
    "SQL Server": [_alias("SQL Server"), _alias("MSSQL")],
    "Cassandra": [_alias("Cassandra")],
    "DynamoDB": [_alias("DynamoDB")],
    "Elasticsearch": [_alias("Elasticsearch"), _alias("Elastic Search"), _alias("OpenSearch")],
    "Snowflake": [_alias("Snowflake")],
    "BigQuery": [_alias("BigQuery")],
    "Redshift": [_alias("Redshift")],
    "Databricks": [_alias("Databricks")],
    "dbt": [_cs("dbt")],
    # ---- data engineering ----
    "Apache Airflow": [_alias("Airflow"), _alias("Apache Airflow")],
    "PySpark": [_alias("PySpark"), _alias("Apache Spark"), _alias("Spark")],
    "Hadoop": [_alias("Hadoop"), _alias("HDFS")],
    "Hive": [_alias("Apache Hive"), _cs("Hive")],
    "Kafka": [_alias("Kafka"), _alias("Apache Kafka")],
    "ETL": [_cs("ETL"), _alias("extract, transform, load"), _alias("extract transform load"),
            _alias("data pipeline"), _alias("data pipelines")],
    "ELT": [_cs("ELT")],
    "Data Modeling": [_alias("data modeling"), _alias("data modelling"), _alias("dimensional modeling")],
    "Data Warehousing": [_alias("data warehouse"), _alias("data warehouses"), _alias("data warehousing")],
    "Data Quality": [_alias("data quality")],
    # ---- ML / AI ----
    "Machine Learning": [_alias("machine learning"), _cs("ML")],
    "Deep Learning": [_alias("deep learning")],
    "Neural Networks": [_alias("neural network"), _alias("neural networks"), _cs("CNN"), _cs("RNN"), _cs("LSTM")],
    "TensorFlow": [_alias("TensorFlow")],
    "Keras": [_alias("Keras")],
    "PyTorch": [_alias("PyTorch")],
    "scikit-learn": [_alias("scikit-learn"), _alias("sklearn"), _alias("scikit learn")],
    "Pandas": [_alias("Pandas")],
    "NumPy": [_alias("NumPy")],
    "XGBoost": [_alias("XGBoost")],
    "Anomaly Detection": [_alias("anomaly detection")],
    "NLP": [_cs("NLP"), _alias("natural language processing")],
    "Computer Vision": [_alias("computer vision"), _alias("OpenCV")],
    "Generative AI": [_alias("generative AI"), _alias("GenAI"), _alias("Gen AI")],
    "LLM API Integration": [_cs("LLM"), _cs("LLMs"), _alias("large language model"),
                            _alias("large language models"), _alias("OpenAI API")],
    "Agentic AI": [_alias("agentic"), _alias("AI agents"), _alias("AI agent"), _alias("LLM agents")],
    "Prompt Engineering": [_alias("prompt engineering")],
    "Embeddings": [_alias("embeddings"), _alias("vector embeddings")],
    "Vector Databases": [_alias("vector database"), _alias("vector databases"), _alias("Pinecone"),
                         _alias("pgvector"), _alias("FAISS")],
    "RAG": [_cs("RAG"), _alias("retrieval-augmented generation"), _alias("retrieval augmented generation")],
    "LangChain": [_alias("LangChain"), _alias("LangGraph"), _alias("LlamaIndex")],
    "Hugging Face": [_alias("Hugging Face"), _alias("HuggingFace")],
    "Gemini API": [_alias("Gemini API"), _alias("Gemini")],
    "GitHub Copilot": [_alias("GitHub Copilot"), _alias("Copilot")],
    "MLOps": [_alias("MLOps")],
    # ---- analytics ----
    "Statistics": [_alias("statistics"), _alias("statistical analysis"), _alias("statistical modeling")],
    "A/B Testing": [_alias("A/B testing"), _alias("A/B tests"), _alias("A/B test"), _alias("split testing")],
    "Tableau": [_alias("Tableau")],
    "Power BI": [_alias("Power BI"), _alias("PowerBI")],
    "Looker": [_alias("Looker")],
    "D3": [_alias("D3.js"), _cs("D3")],
    "Streamlit": [_alias("Streamlit")],
    "Plotly": [_alias("Plotly")],
    "Microsoft Excel": [_cs("Excel"), _alias("Microsoft Excel"), _alias("MS Excel")],
    "Data Visualization": [_alias("data visualization"), _alias("data visualisation")],
    "BeautifulSoup": [_alias("BeautifulSoup"), _alias("Beautiful Soup"), _cs("bs4")],
    # ---- cloud / devops ----
    "AWS": [_cs("AWS"), _alias("Amazon Web Services"), _cs("EC2"), _cs("S3"), _alias("AWS Lambda")],
    "Azure": [_alias("Azure")],
    "GCP": [_cs("GCP"), _alias("Google Cloud"), _alias("Google Cloud Platform")],
    "Docker": [_alias("Docker")],
    "Kubernetes": [_alias("Kubernetes"), _cs("K8s"), _cs("k8s")],
    "Terraform": [_alias("Terraform")],
    "GitHub Actions": [_alias("GitHub Actions")],
    "Jenkins": [_alias("Jenkins")],
    "CI/CD": [r"(?i:(?<![\w])CI\s*/\s*CD(?![\w]))", _alias("continuous integration"),
              _alias("continuous delivery"), _alias("continuous deployment")],
    "Git": [_alias("Git"), r"(?i:(?<![\w+#/.-])GitHub(?![\w+#-]|\s+(?:actions|copilot)))"],
    "Linux": [_alias("Linux"), _alias("Unix")],
    "Prometheus": [_alias("Prometheus")],
    "Grafana": [_alias("Grafana")],
    "Monitoring": [_alias("monitoring"), _alias("observability")],
    "cProfile": [_alias("cProfile")],
    # ---- testing ----
    "pytest": [_alias("pytest")],
    "unittest": [_alias("unittest")],
    "Automated Testing": [_alias("automated testing"), _alias("test automation"), _alias("unit testing"),
                          _alias("unit tests"), _alias("automated tests")],
    "Selenium": [_alias("Selenium")],
    "Jest": [_cs("Jest")],
    # ---- fundamentals / process ----
    "Object-Oriented Design": [_alias("object-oriented"), _alias("object oriented"), _cs("OOP"), _cs("OOD")],
    "Design Patterns": [_alias("design patterns")],
    "Data Structures": [_alias("data structures")],
    "Algorithms": [_alias("algorithms")],
    "Debugging": [_alias("debugging"), _alias("troubleshooting")],
    "Distributed Systems": [_alias("distributed systems"), _alias("distributed computing")],
    "System Design": [_alias("system design")],
    "Agile": [_alias("Agile"), _alias("Scrum")],
    "SDLC": [_cs("SDLC"), _alias("software development life cycle"), _alias("software development lifecycle")],
    # ---- mobile ----
    "Android": [_alias("Android")],
    "iOS": [_cs("iOS")],
}


@dataclass
class MatchResult:
    keywords: list[str]               # canonical keywords found in the posting
    can_defend: list[str]
    learning: list[str]
    true_gaps: list[str]
    pct_can_defend: float | None = None
    pct_learning: float | None = None
    pct_projected: float | None = None
    extra: dict = field(default_factory=dict)


class KeywordMatcher:
    def __init__(self, skills_path: Path = SKILLS_PATH, skills: dict | None = None):
        if skills is None:
            skills = json.loads(Path(skills_path).read_text())
        self.taxonomy: dict[str, list[re.Pattern]] = {
            name: [re.compile(p) for p in pats] for name, pats in TAXONOMY.items()
        }
        self.can_defend = {self._canonical(s) for s in skills.get("can_defend", [])}
        self.learning = {self._canonical(s) for s in skills.get("learning", [])} - self.can_defend

    def _canonical(self, skill: str) -> str:
        """Map a skills.json entry to its taxonomy name (or add it as a new keyword)."""
        for name, patterns in self.taxonomy.items():
            if name.lower() == skill.lower():
                return name
        for name, patterns in self.taxonomy.items():
            if any(p.fullmatch(skill) for p in patterns):
                return name
        self.taxonomy[skill] = [re.compile(_alias(skill))]
        return skill

    def extract(self, text: str) -> list[str]:
        text = text or ""
        return sorted(name for name, pats in self.taxonomy.items() if any(p.search(text) for p in pats))

    def match(self, text: str) -> MatchResult:
        found = self.extract(text)
        can = [k for k in found if k in self.can_defend]
        learn = [k for k in found if k in self.learning]
        gaps = [k for k in found if k not in self.can_defend and k not in self.learning]
        res = MatchResult(found, can, learn, gaps)
        if found:
            n = len(found)
            res.pct_can_defend = round(100 * len(can) / n, 1)
            res.pct_learning = round(100 * len(learn) / n, 1)
            res.pct_projected = round(res.pct_can_defend + res.pct_learning, 1)
        return res
