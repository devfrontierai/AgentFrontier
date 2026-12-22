"""AgentFrontier: a configuration-driven data source SDK. One engine per protocol, one JSON file per source.

Python edition of the shared AgentFrontier spec; it produces the same canonical records as the Java edition.
"""

from .agents import (AgentDeployer, AgentFactory, AgentPlatform, AgentResult, AgentSpec, AuthenticatedIdentity,
                     DeployedAgentResource, DeploymentConfig, DeploymentResult, FoundryMemoryManager, InMemoryStore,
                     KnowledgeGraphSQLGenerator, LLMConfig, LLMGateway, MCPAuthConfig, MCPAuthenticator, MCPAuthMode,
                     MetadataKnowledgeGraph, MultiAgentOrchestrator, SQLiteMemoryStore)
from .definitions import DefinitionRegistry, Facts, Level, SourceDefinition, VersionRange
from .engine import EngineSession
from .envelope import EnvelopeBuilder, Event
from .errors import AgentFrontierError
from .governance import GovernedSessionSQL, GovernedSQLResult
from .incremental import CheckpointStore, FileCheckpointStore, MemoryCheckpointStore
from .model import (AuthConfig, Category, Column, ConnectionConfig, Page, QueryRequest, QueryResult, Record, Scope,
                    SessionStats, Snapshot, SourceInfo, TestResult)
from .pipeline import Cancellation, Pipeline, PipelineConfig, RunReport
from .sdk import AgentFrontier
from .secrets import AzureKeyVaultSecretResolver, SecretResolver, Secrets
from .sinks import MemorySink, RunContext, Sink, SinkProvider

SourceSession = EngineSession

__version__ = "0.6.2"

__all__ = [
    "AgentDeployer", "AgentFactory", "AgentFrontier", "AgentFrontierError", "AgentPlatform", "AgentResult",
    "AgentSpec", "AuthConfig", "AuthenticatedIdentity", "AzureKeyVaultSecretResolver", "Cancellation", "Category",
    "CheckpointStore", "Column", "ConnectionConfig", "DefinitionRegistry", "DeployedAgentResource", "DeploymentConfig",
    "DeploymentResult", "FileCheckpointStore", "FoundryMemoryManager", "InMemoryStore", "LLMConfig", "LLMGateway",
    "MCPAuthConfig", "MCPAuthMode", "MCPAuthenticator", "MemoryCheckpointStore", "EngineSession", "EnvelopeBuilder",
    "Event", "Facts", "Level", "MemorySink", "MultiAgentOrchestrator", "Page", "Pipeline", "PipelineConfig",
    "QueryRequest", "QueryResult", "Record", "RunContext", "RunReport", "Scope", "SecretResolver", "Secrets", "SessionStats",
    "Sink", "SinkProvider", "Snapshot", "SourceDefinition", "SourceInfo", "SourceSession", "SQLiteMemoryStore",
    "TestResult", "VersionRange", "__version__",
]
