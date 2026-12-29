from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class IngestEnvelope(_message.Message):
    __slots__ = ("protocol_version", "agent_id", "agent_version", "sequence", "sent_at_unix_micros", "scan_part_count", "scan_part_index", "server_info", "statements", "activity", "databases", "tables", "database_sizes", "relation_sizes", "index_sizes", "relation_schemas", "index_usage", "vacuum_progress", "bgwriter", "replication", "io_stats", "locks", "table_io", "replication_slots", "archiver", "xmin_horizon", "settings", "extensions", "statement_dictionary", "hypertables", "timescale_jobs", "continuous_aggregates", "backend_activity", "logical_decoding", "publications", "column_stats", "statements_info", "sequences", "empty_reads", "database_inventory", "connection_probe", "diagnostics")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    AGENT_VERSION_FIELD_NUMBER: _ClassVar[int]
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    SENT_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    SCAN_PART_COUNT_FIELD_NUMBER: _ClassVar[int]
    SCAN_PART_INDEX_FIELD_NUMBER: _ClassVar[int]
    SERVER_INFO_FIELD_NUMBER: _ClassVar[int]
    STATEMENTS_FIELD_NUMBER: _ClassVar[int]
    ACTIVITY_FIELD_NUMBER: _ClassVar[int]
    DATABASES_FIELD_NUMBER: _ClassVar[int]
    TABLES_FIELD_NUMBER: _ClassVar[int]
    DATABASE_SIZES_FIELD_NUMBER: _ClassVar[int]
    RELATION_SIZES_FIELD_NUMBER: _ClassVar[int]
    INDEX_SIZES_FIELD_NUMBER: _ClassVar[int]
    RELATION_SCHEMAS_FIELD_NUMBER: _ClassVar[int]
    INDEX_USAGE_FIELD_NUMBER: _ClassVar[int]
    VACUUM_PROGRESS_FIELD_NUMBER: _ClassVar[int]
    BGWRITER_FIELD_NUMBER: _ClassVar[int]
    REPLICATION_FIELD_NUMBER: _ClassVar[int]
    IO_STATS_FIELD_NUMBER: _ClassVar[int]
    LOCKS_FIELD_NUMBER: _ClassVar[int]
    TABLE_IO_FIELD_NUMBER: _ClassVar[int]
    REPLICATION_SLOTS_FIELD_NUMBER: _ClassVar[int]
    ARCHIVER_FIELD_NUMBER: _ClassVar[int]
    XMIN_HORIZON_FIELD_NUMBER: _ClassVar[int]
    SETTINGS_FIELD_NUMBER: _ClassVar[int]
    EXTENSIONS_FIELD_NUMBER: _ClassVar[int]
    STATEMENT_DICTIONARY_FIELD_NUMBER: _ClassVar[int]
    HYPERTABLES_FIELD_NUMBER: _ClassVar[int]
    TIMESCALE_JOBS_FIELD_NUMBER: _ClassVar[int]
    CONTINUOUS_AGGREGATES_FIELD_NUMBER: _ClassVar[int]
    BACKEND_ACTIVITY_FIELD_NUMBER: _ClassVar[int]
    LOGICAL_DECODING_FIELD_NUMBER: _ClassVar[int]
    PUBLICATIONS_FIELD_NUMBER: _ClassVar[int]
    COLUMN_STATS_FIELD_NUMBER: _ClassVar[int]
    STATEMENTS_INFO_FIELD_NUMBER: _ClassVar[int]
    SEQUENCES_FIELD_NUMBER: _ClassVar[int]
    EMPTY_READS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_INVENTORY_FIELD_NUMBER: _ClassVar[int]
    CONNECTION_PROBE_FIELD_NUMBER: _ClassVar[int]
    DIAGNOSTICS_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    agent_id: str
    agent_version: str
    sequence: int
    sent_at_unix_micros: int
    scan_part_count: int
    scan_part_index: int
    server_info: ServerInfo
    statements: _containers.RepeatedCompositeFieldContainer[StatementSample]
    activity: _containers.RepeatedCompositeFieldContainer[ActivitySample]
    databases: _containers.RepeatedCompositeFieldContainer[DatabaseSample]
    tables: _containers.RepeatedCompositeFieldContainer[TableSample]
    database_sizes: _containers.RepeatedCompositeFieldContainer[DatabaseSizeSnapshot]
    relation_sizes: _containers.RepeatedCompositeFieldContainer[RelationSizeSnapshot]
    index_sizes: _containers.RepeatedCompositeFieldContainer[IndexSizeSnapshot]
    relation_schemas: _containers.RepeatedCompositeFieldContainer[RelationSchemaSnapshot]
    index_usage: _containers.RepeatedCompositeFieldContainer[IndexUsageSample]
    vacuum_progress: _containers.RepeatedCompositeFieldContainer[VacuumProgressSample]
    bgwriter: _containers.RepeatedCompositeFieldContainer[BgwriterSample]
    replication: _containers.RepeatedCompositeFieldContainer[ReplicationSample]
    io_stats: _containers.RepeatedCompositeFieldContainer[IoSample]
    locks: _containers.RepeatedCompositeFieldContainer[LockSnapshot]
    table_io: _containers.RepeatedCompositeFieldContainer[TableIoSample]
    replication_slots: _containers.RepeatedCompositeFieldContainer[ReplicationSlotSample]
    archiver: ArchiverSample
    xmin_horizon: XminHorizonSample
    settings: SettingsSnapshot
    extensions: _containers.RepeatedCompositeFieldContainer[ExtensionRow]
    statement_dictionary: _containers.RepeatedCompositeFieldContainer[StatementText]
    hypertables: _containers.RepeatedCompositeFieldContainer[HypertableSnapshot]
    timescale_jobs: _containers.RepeatedCompositeFieldContainer[TimescaleJobStat]
    continuous_aggregates: _containers.RepeatedCompositeFieldContainer[ContinuousAggregateSnapshot]
    backend_activity: _containers.RepeatedCompositeFieldContainer[BackendActivityBatch]
    logical_decoding: _containers.RepeatedCompositeFieldContainer[LogicalDecodingSample]
    publications: _containers.RepeatedCompositeFieldContainer[PublicationSnapshot]
    column_stats: _containers.RepeatedCompositeFieldContainer[ColumnStatsSnapshot]
    statements_info: StatementsInfoSample
    sequences: _containers.RepeatedCompositeFieldContainer[SequenceSample]
    empty_reads: _containers.RepeatedCompositeFieldContainer[EmptyRead]
    database_inventory: DatabaseInventory
    connection_probe: ConnectionProbe
    diagnostics: _containers.RepeatedCompositeFieldContainer[DiagnosticSnapshot]
    def __init__(self, protocol_version: _Optional[int] = ..., agent_id: _Optional[str] = ..., agent_version: _Optional[str] = ..., sequence: _Optional[int] = ..., sent_at_unix_micros: _Optional[int] = ..., scan_part_count: _Optional[int] = ..., scan_part_index: _Optional[int] = ..., server_info: _Optional[_Union[ServerInfo, _Mapping]] = ..., statements: _Optional[_Iterable[_Union[StatementSample, _Mapping]]] = ..., activity: _Optional[_Iterable[_Union[ActivitySample, _Mapping]]] = ..., databases: _Optional[_Iterable[_Union[DatabaseSample, _Mapping]]] = ..., tables: _Optional[_Iterable[_Union[TableSample, _Mapping]]] = ..., database_sizes: _Optional[_Iterable[_Union[DatabaseSizeSnapshot, _Mapping]]] = ..., relation_sizes: _Optional[_Iterable[_Union[RelationSizeSnapshot, _Mapping]]] = ..., index_sizes: _Optional[_Iterable[_Union[IndexSizeSnapshot, _Mapping]]] = ..., relation_schemas: _Optional[_Iterable[_Union[RelationSchemaSnapshot, _Mapping]]] = ..., index_usage: _Optional[_Iterable[_Union[IndexUsageSample, _Mapping]]] = ..., vacuum_progress: _Optional[_Iterable[_Union[VacuumProgressSample, _Mapping]]] = ..., bgwriter: _Optional[_Iterable[_Union[BgwriterSample, _Mapping]]] = ..., replication: _Optional[_Iterable[_Union[ReplicationSample, _Mapping]]] = ..., io_stats: _Optional[_Iterable[_Union[IoSample, _Mapping]]] = ..., locks: _Optional[_Iterable[_Union[LockSnapshot, _Mapping]]] = ..., table_io: _Optional[_Iterable[_Union[TableIoSample, _Mapping]]] = ..., replication_slots: _Optional[_Iterable[_Union[ReplicationSlotSample, _Mapping]]] = ..., archiver: _Optional[_Union[ArchiverSample, _Mapping]] = ..., xmin_horizon: _Optional[_Union[XminHorizonSample, _Mapping]] = ..., settings: _Optional[_Union[SettingsSnapshot, _Mapping]] = ..., extensions: _Optional[_Iterable[_Union[ExtensionRow, _Mapping]]] = ..., statement_dictionary: _Optional[_Iterable[_Union[StatementText, _Mapping]]] = ..., hypertables: _Optional[_Iterable[_Union[HypertableSnapshot, _Mapping]]] = ..., timescale_jobs: _Optional[_Iterable[_Union[TimescaleJobStat, _Mapping]]] = ..., continuous_aggregates: _Optional[_Iterable[_Union[ContinuousAggregateSnapshot, _Mapping]]] = ..., backend_activity: _Optional[_Iterable[_Union[BackendActivityBatch, _Mapping]]] = ..., logical_decoding: _Optional[_Iterable[_Union[LogicalDecodingSample, _Mapping]]] = ..., publications: _Optional[_Iterable[_Union[PublicationSnapshot, _Mapping]]] = ..., column_stats: _Optional[_Iterable[_Union[ColumnStatsSnapshot, _Mapping]]] = ..., statements_info: _Optional[_Union[StatementsInfoSample, _Mapping]] = ..., sequences: _Optional[_Iterable[_Union[SequenceSample, _Mapping]]] = ..., empty_reads: _Optional[_Iterable[_Union[EmptyRead, _Mapping]]] = ..., database_inventory: _Optional[_Union[DatabaseInventory, _Mapping]] = ..., connection_probe: _Optional[_Union[ConnectionProbe, _Mapping]] = ..., diagnostics: _Optional[_Iterable[_Union[DiagnosticSnapshot, _Mapping]]] = ...) -> None: ...

class DiagnosticSnapshot(_message.Message):
    __slots__ = ("source", "database", "sampled_at_unix_micros", "records", "truncated")
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    RECORDS_FIELD_NUMBER: _ClassVar[int]
    TRUNCATED_FIELD_NUMBER: _ClassVar[int]
    source: str
    database: str
    sampled_at_unix_micros: int
    records: _containers.RepeatedScalarFieldContainer[str]
    truncated: bool
    def __init__(self, source: _Optional[str] = ..., database: _Optional[str] = ..., sampled_at_unix_micros: _Optional[int] = ..., records: _Optional[_Iterable[str]] = ..., truncated: _Optional[bool] = ...) -> None: ...

class DatabaseInventory(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "databases")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASES_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    databases: _containers.RepeatedCompositeFieldContainer[MonitoredDatabase]
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., databases: _Optional[_Iterable[_Union[MonitoredDatabase, _Mapping]]] = ...) -> None: ...

class MonitoredDatabase(_message.Message):
    __slots__ = ("name", "oid", "reachable", "xid_age", "multixact_age", "failed_collectors", "connection_limit", "timescale_installed", "extended_stats_via_helper")
    NAME_FIELD_NUMBER: _ClassVar[int]
    OID_FIELD_NUMBER: _ClassVar[int]
    REACHABLE_FIELD_NUMBER: _ClassVar[int]
    XID_AGE_FIELD_NUMBER: _ClassVar[int]
    MULTIXACT_AGE_FIELD_NUMBER: _ClassVar[int]
    FAILED_COLLECTORS_FIELD_NUMBER: _ClassVar[int]
    CONNECTION_LIMIT_FIELD_NUMBER: _ClassVar[int]
    TIMESCALE_INSTALLED_FIELD_NUMBER: _ClassVar[int]
    EXTENDED_STATS_VIA_HELPER_FIELD_NUMBER: _ClassVar[int]
    name: str
    oid: int
    reachable: bool
    xid_age: int
    multixact_age: int
    failed_collectors: _containers.RepeatedScalarFieldContainer[str]
    connection_limit: int
    timescale_installed: bool
    extended_stats_via_helper: bool
    def __init__(self, name: _Optional[str] = ..., oid: _Optional[int] = ..., reachable: _Optional[bool] = ..., xid_age: _Optional[int] = ..., multixact_age: _Optional[int] = ..., failed_collectors: _Optional[_Iterable[str]] = ..., connection_limit: _Optional[int] = ..., timescale_installed: _Optional[bool] = ..., extended_stats_via_helper: _Optional[bool] = ...) -> None: ...

class ConnectionProbe(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "reachable")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    REACHABLE_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    reachable: bool
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., reachable: _Optional[bool] = ...) -> None: ...

class EmptyRead(_message.Message):
    __slots__ = ("source", "database", "sampled_at_unix_micros")
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    source: str
    database: str
    sampled_at_unix_micros: int
    def __init__(self, source: _Optional[str] = ..., database: _Optional[str] = ..., sampled_at_unix_micros: _Optional[int] = ...) -> None: ...

class SequenceSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "sequence", "last_value", "max_value", "start_value", "increment_by", "min_value", "position_known", "owned_column_type", "scan_size")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    LAST_VALUE_FIELD_NUMBER: _ClassVar[int]
    MAX_VALUE_FIELD_NUMBER: _ClassVar[int]
    START_VALUE_FIELD_NUMBER: _ClassVar[int]
    INCREMENT_BY_FIELD_NUMBER: _ClassVar[int]
    MIN_VALUE_FIELD_NUMBER: _ClassVar[int]
    POSITION_KNOWN_FIELD_NUMBER: _ClassVar[int]
    OWNED_COLUMN_TYPE_FIELD_NUMBER: _ClassVar[int]
    SCAN_SIZE_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    sequence: str
    last_value: int
    max_value: int
    start_value: int
    increment_by: int
    min_value: int
    position_known: bool
    owned_column_type: str
    scan_size: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., sequence: _Optional[str] = ..., last_value: _Optional[int] = ..., max_value: _Optional[int] = ..., start_value: _Optional[int] = ..., increment_by: _Optional[int] = ..., min_value: _Optional[int] = ..., position_known: _Optional[bool] = ..., owned_column_type: _Optional[str] = ..., scan_size: _Optional[int] = ...) -> None: ...

class StatementsInfoSample(_message.Message):
    __slots__ = ("source_epoch", "sampled_at_unix_micros", "stats_reset_unix_micros", "dealloc")
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATS_RESET_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DEALLOC_FIELD_NUMBER: _ClassVar[int]
    source_epoch: int
    sampled_at_unix_micros: int
    stats_reset_unix_micros: int
    dealloc: int
    def __init__(self, source_epoch: _Optional[int] = ..., sampled_at_unix_micros: _Optional[int] = ..., stats_reset_unix_micros: _Optional[int] = ..., dealloc: _Optional[int] = ...) -> None: ...

class IngestAck(_message.Message):
    __slots__ = ("accepted_sequence", "server_time_unix_micros", "retry_after_ms")
    ACCEPTED_SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    SERVER_TIME_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    RETRY_AFTER_MS_FIELD_NUMBER: _ClassVar[int]
    accepted_sequence: int
    server_time_unix_micros: int
    retry_after_ms: int
    def __init__(self, accepted_sequence: _Optional[int] = ..., server_time_unix_micros: _Optional[int] = ..., retry_after_ms: _Optional[int] = ...) -> None: ...

class ServerInfo(_message.Message):
    __slots__ = ("server_version", "server_version_num", "hostname_hint", "pg_stat_statements_present", "track_io_timing", "log_min_duration_statement_ms", "primary_or_replica", "postgres_uptime_seconds", "all_session_stats_visible", "refreshes_catalogs")
    SERVER_VERSION_FIELD_NUMBER: _ClassVar[int]
    SERVER_VERSION_NUM_FIELD_NUMBER: _ClassVar[int]
    HOSTNAME_HINT_FIELD_NUMBER: _ClassVar[int]
    PG_STAT_STATEMENTS_PRESENT_FIELD_NUMBER: _ClassVar[int]
    TRACK_IO_TIMING_FIELD_NUMBER: _ClassVar[int]
    LOG_MIN_DURATION_STATEMENT_MS_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_OR_REPLICA_FIELD_NUMBER: _ClassVar[int]
    POSTGRES_UPTIME_SECONDS_FIELD_NUMBER: _ClassVar[int]
    ALL_SESSION_STATS_VISIBLE_FIELD_NUMBER: _ClassVar[int]
    REFRESHES_CATALOGS_FIELD_NUMBER: _ClassVar[int]
    server_version: str
    server_version_num: int
    hostname_hint: str
    pg_stat_statements_present: bool
    track_io_timing: bool
    log_min_duration_statement_ms: int
    primary_or_replica: str
    postgres_uptime_seconds: int
    all_session_stats_visible: bool
    refreshes_catalogs: bool
    def __init__(self, server_version: _Optional[str] = ..., server_version_num: _Optional[int] = ..., hostname_hint: _Optional[str] = ..., pg_stat_statements_present: _Optional[bool] = ..., track_io_timing: _Optional[bool] = ..., log_min_duration_statement_ms: _Optional[int] = ..., primary_or_replica: _Optional[str] = ..., postgres_uptime_seconds: _Optional[int] = ..., all_session_stats_visible: _Optional[bool] = ..., refreshes_catalogs: _Optional[bool] = ...) -> None: ...

class StatementText(_message.Message):
    __slots__ = ("fingerprint", "normalized_text", "tables", "scrubbed")
    FINGERPRINT_FIELD_NUMBER: _ClassVar[int]
    NORMALIZED_TEXT_FIELD_NUMBER: _ClassVar[int]
    TABLES_FIELD_NUMBER: _ClassVar[int]
    SCRUBBED_FIELD_NUMBER: _ClassVar[int]
    fingerprint: int
    normalized_text: str
    tables: _containers.RepeatedCompositeFieldContainer[QueryTable]
    scrubbed: bool
    def __init__(self, fingerprint: _Optional[int] = ..., normalized_text: _Optional[str] = ..., tables: _Optional[_Iterable[_Union[QueryTable, _Mapping]]] = ..., scrubbed: _Optional[bool] = ...) -> None: ...

class QueryTable(_message.Message):
    __slots__ = ("schema", "relation", "is_write")
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    IS_WRITE_FIELD_NUMBER: _ClassVar[int]
    schema: str
    relation: str
    is_write: bool
    def __init__(self, schema: _Optional[str] = ..., relation: _Optional[str] = ..., is_write: _Optional[bool] = ...) -> None: ...

class StatementSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "stats_reset_unix_micros", "fingerprint", "database", "username", "calls", "total_exec_time_ms", "total_plan_time_ms", "rows", "shared_blks_hit", "shared_blks_read", "shared_blks_dirtied", "shared_blks_written", "blk_read_time_ms", "blk_write_time_ms", "wal_records", "wal_fpi", "wal_bytes", "temp_blks_read", "temp_blks_written", "counters_since_unix_micros", "source_epoch")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATS_RESET_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    FINGERPRINT_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    USERNAME_FIELD_NUMBER: _ClassVar[int]
    CALLS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_EXEC_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_PLAN_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    ROWS_FIELD_NUMBER: _ClassVar[int]
    SHARED_BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    SHARED_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    SHARED_BLKS_DIRTIED_FIELD_NUMBER: _ClassVar[int]
    SHARED_BLKS_WRITTEN_FIELD_NUMBER: _ClassVar[int]
    BLK_READ_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    BLK_WRITE_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    WAL_RECORDS_FIELD_NUMBER: _ClassVar[int]
    WAL_FPI_FIELD_NUMBER: _ClassVar[int]
    WAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    TEMP_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    TEMP_BLKS_WRITTEN_FIELD_NUMBER: _ClassVar[int]
    COUNTERS_SINCE_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    stats_reset_unix_micros: int
    fingerprint: int
    database: str
    username: str
    calls: int
    total_exec_time_ms: float
    total_plan_time_ms: float
    rows: float
    shared_blks_hit: int
    shared_blks_read: int
    shared_blks_dirtied: int
    shared_blks_written: int
    blk_read_time_ms: float
    blk_write_time_ms: float
    wal_records: int
    wal_fpi: int
    wal_bytes: int
    temp_blks_read: int
    temp_blks_written: int
    counters_since_unix_micros: int
    source_epoch: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., stats_reset_unix_micros: _Optional[int] = ..., fingerprint: _Optional[int] = ..., database: _Optional[str] = ..., username: _Optional[str] = ..., calls: _Optional[int] = ..., total_exec_time_ms: _Optional[float] = ..., total_plan_time_ms: _Optional[float] = ..., rows: _Optional[float] = ..., shared_blks_hit: _Optional[int] = ..., shared_blks_read: _Optional[int] = ..., shared_blks_dirtied: _Optional[int] = ..., shared_blks_written: _Optional[int] = ..., blk_read_time_ms: _Optional[float] = ..., blk_write_time_ms: _Optional[float] = ..., wal_records: _Optional[int] = ..., wal_fpi: _Optional[int] = ..., wal_bytes: _Optional[int] = ..., temp_blks_read: _Optional[int] = ..., temp_blks_written: _Optional[int] = ..., counters_since_unix_micros: _Optional[int] = ..., source_epoch: _Optional[int] = ...) -> None: ...

class ActivitySample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "backends_active", "backends_idle", "backends_idle_in_transaction", "backends_waiting", "wait_events", "longest_running")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    BACKENDS_ACTIVE_FIELD_NUMBER: _ClassVar[int]
    BACKENDS_IDLE_FIELD_NUMBER: _ClassVar[int]
    BACKENDS_IDLE_IN_TRANSACTION_FIELD_NUMBER: _ClassVar[int]
    BACKENDS_WAITING_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENTS_FIELD_NUMBER: _ClassVar[int]
    LONGEST_RUNNING_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    backends_active: int
    backends_idle: int
    backends_idle_in_transaction: int
    backends_waiting: int
    wait_events: _containers.RepeatedCompositeFieldContainer[WaitEventBucket]
    longest_running: LongQuery
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., backends_active: _Optional[int] = ..., backends_idle: _Optional[int] = ..., backends_idle_in_transaction: _Optional[int] = ..., backends_waiting: _Optional[int] = ..., wait_events: _Optional[_Iterable[_Union[WaitEventBucket, _Mapping]]] = ..., longest_running: _Optional[_Union[LongQuery, _Mapping]] = ...) -> None: ...

class WaitEventBucket(_message.Message):
    __slots__ = ("wait_event_type", "wait_event", "count")
    WAIT_EVENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_FIELD_NUMBER: _ClassVar[int]
    COUNT_FIELD_NUMBER: _ClassVar[int]
    wait_event_type: str
    wait_event: str
    count: int
    def __init__(self, wait_event_type: _Optional[str] = ..., wait_event: _Optional[str] = ..., count: _Optional[int] = ...) -> None: ...

class LongQuery(_message.Message):
    __slots__ = ("query_start_unix_micros", "xact_start_unix_micros", "state", "database", "username", "application_name", "fingerprint", "wait_event_type", "wait_event")
    QUERY_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    XACT_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    USERNAME_FIELD_NUMBER: _ClassVar[int]
    APPLICATION_NAME_FIELD_NUMBER: _ClassVar[int]
    FINGERPRINT_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_FIELD_NUMBER: _ClassVar[int]
    query_start_unix_micros: int
    xact_start_unix_micros: int
    state: str
    database: str
    username: str
    application_name: str
    fingerprint: int
    wait_event_type: str
    wait_event: str
    def __init__(self, query_start_unix_micros: _Optional[int] = ..., xact_start_unix_micros: _Optional[int] = ..., state: _Optional[str] = ..., database: _Optional[str] = ..., username: _Optional[str] = ..., application_name: _Optional[str] = ..., fingerprint: _Optional[int] = ..., wait_event_type: _Optional[str] = ..., wait_event: _Optional[str] = ...) -> None: ...

class BackendActivityBatch(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "backends")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    BACKENDS_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    backends: _containers.RepeatedCompositeFieldContainer[BackendActivity]
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., backends: _Optional[_Iterable[_Union[BackendActivity, _Mapping]]] = ...) -> None: ...

class BackendActivity(_message.Message):
    __slots__ = ("pid", "database", "username", "application_name", "client_addr", "backend_type", "state", "wait_event_type", "wait_event", "fingerprint", "backend_start_unix_micros", "xact_start_unix_micros", "query_start_unix_micros", "state_change_unix_micros", "backend_xid", "backend_xmin", "blocking_pids")
    PID_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    USERNAME_FIELD_NUMBER: _ClassVar[int]
    APPLICATION_NAME_FIELD_NUMBER: _ClassVar[int]
    CLIENT_ADDR_FIELD_NUMBER: _ClassVar[int]
    BACKEND_TYPE_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_FIELD_NUMBER: _ClassVar[int]
    FINGERPRINT_FIELD_NUMBER: _ClassVar[int]
    BACKEND_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    XACT_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    QUERY_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATE_CHANGE_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    BACKEND_XID_FIELD_NUMBER: _ClassVar[int]
    BACKEND_XMIN_FIELD_NUMBER: _ClassVar[int]
    BLOCKING_PIDS_FIELD_NUMBER: _ClassVar[int]
    pid: int
    database: str
    username: str
    application_name: str
    client_addr: str
    backend_type: str
    state: str
    wait_event_type: str
    wait_event: str
    fingerprint: int
    backend_start_unix_micros: int
    xact_start_unix_micros: int
    query_start_unix_micros: int
    state_change_unix_micros: int
    backend_xid: int
    backend_xmin: int
    blocking_pids: _containers.RepeatedScalarFieldContainer[int]
    def __init__(self, pid: _Optional[int] = ..., database: _Optional[str] = ..., username: _Optional[str] = ..., application_name: _Optional[str] = ..., client_addr: _Optional[str] = ..., backend_type: _Optional[str] = ..., state: _Optional[str] = ..., wait_event_type: _Optional[str] = ..., wait_event: _Optional[str] = ..., fingerprint: _Optional[int] = ..., backend_start_unix_micros: _Optional[int] = ..., xact_start_unix_micros: _Optional[int] = ..., query_start_unix_micros: _Optional[int] = ..., state_change_unix_micros: _Optional[int] = ..., backend_xid: _Optional[int] = ..., backend_xmin: _Optional[int] = ..., blocking_pids: _Optional[_Iterable[int]] = ...) -> None: ...

class DatabaseSample(_message.Message):
    __slots__ = ("source_epoch", "sampled_at_unix_micros", "stats_reset_unix_micros", "database", "numbackends", "xact_commit", "xact_rollback", "blks_read", "blks_hit", "tup_returned", "tup_fetched", "tup_inserted", "tup_updated", "tup_deleted", "conflicts", "temp_files", "temp_bytes", "deadlocks", "blk_read_time_ms", "blk_write_time_ms", "sessions", "sessions_abandoned", "sessions_fatal", "sessions_killed")
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATS_RESET_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    NUMBACKENDS_FIELD_NUMBER: _ClassVar[int]
    XACT_COMMIT_FIELD_NUMBER: _ClassVar[int]
    XACT_ROLLBACK_FIELD_NUMBER: _ClassVar[int]
    BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    TUP_RETURNED_FIELD_NUMBER: _ClassVar[int]
    TUP_FETCHED_FIELD_NUMBER: _ClassVar[int]
    TUP_INSERTED_FIELD_NUMBER: _ClassVar[int]
    TUP_UPDATED_FIELD_NUMBER: _ClassVar[int]
    TUP_DELETED_FIELD_NUMBER: _ClassVar[int]
    CONFLICTS_FIELD_NUMBER: _ClassVar[int]
    TEMP_FILES_FIELD_NUMBER: _ClassVar[int]
    TEMP_BYTES_FIELD_NUMBER: _ClassVar[int]
    DEADLOCKS_FIELD_NUMBER: _ClassVar[int]
    BLK_READ_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    BLK_WRITE_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    SESSIONS_FIELD_NUMBER: _ClassVar[int]
    SESSIONS_ABANDONED_FIELD_NUMBER: _ClassVar[int]
    SESSIONS_FATAL_FIELD_NUMBER: _ClassVar[int]
    SESSIONS_KILLED_FIELD_NUMBER: _ClassVar[int]
    source_epoch: int
    sampled_at_unix_micros: int
    stats_reset_unix_micros: int
    database: str
    numbackends: int
    xact_commit: int
    xact_rollback: int
    blks_read: int
    blks_hit: int
    tup_returned: int
    tup_fetched: int
    tup_inserted: int
    tup_updated: int
    tup_deleted: int
    conflicts: int
    temp_files: int
    temp_bytes: int
    deadlocks: int
    blk_read_time_ms: float
    blk_write_time_ms: float
    sessions: int
    sessions_abandoned: int
    sessions_fatal: int
    sessions_killed: int
    def __init__(self, source_epoch: _Optional[int] = ..., sampled_at_unix_micros: _Optional[int] = ..., stats_reset_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., numbackends: _Optional[int] = ..., xact_commit: _Optional[int] = ..., xact_rollback: _Optional[int] = ..., blks_read: _Optional[int] = ..., blks_hit: _Optional[int] = ..., tup_returned: _Optional[int] = ..., tup_fetched: _Optional[int] = ..., tup_inserted: _Optional[int] = ..., tup_updated: _Optional[int] = ..., tup_deleted: _Optional[int] = ..., conflicts: _Optional[int] = ..., temp_files: _Optional[int] = ..., temp_bytes: _Optional[int] = ..., deadlocks: _Optional[int] = ..., blk_read_time_ms: _Optional[float] = ..., blk_write_time_ms: _Optional[float] = ..., sessions: _Optional[int] = ..., sessions_abandoned: _Optional[int] = ..., sessions_fatal: _Optional[int] = ..., sessions_killed: _Optional[int] = ...) -> None: ...

class TableSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "relation", "parent_schema", "parent_relation", "seq_scan", "seq_tup_read", "idx_scan", "idx_tup_fetch", "n_tup_ins", "n_tup_upd", "n_tup_del", "n_tup_hot_upd", "n_live_tup", "n_dead_tup", "last_vacuum_unix_micros", "last_autovacuum_unix_micros", "last_analyze_unix_micros", "last_autoanalyze_unix_micros", "vacuum_count", "autovacuum_count", "analyze_count", "autoanalyze_count", "frozen_xid_age", "n_mod_since_analyze", "source_epoch")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_RELATION_FIELD_NUMBER: _ClassVar[int]
    SEQ_SCAN_FIELD_NUMBER: _ClassVar[int]
    SEQ_TUP_READ_FIELD_NUMBER: _ClassVar[int]
    IDX_SCAN_FIELD_NUMBER: _ClassVar[int]
    IDX_TUP_FETCH_FIELD_NUMBER: _ClassVar[int]
    N_TUP_INS_FIELD_NUMBER: _ClassVar[int]
    N_TUP_UPD_FIELD_NUMBER: _ClassVar[int]
    N_TUP_DEL_FIELD_NUMBER: _ClassVar[int]
    N_TUP_HOT_UPD_FIELD_NUMBER: _ClassVar[int]
    N_LIVE_TUP_FIELD_NUMBER: _ClassVar[int]
    N_DEAD_TUP_FIELD_NUMBER: _ClassVar[int]
    LAST_VACUUM_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    LAST_AUTOVACUUM_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    LAST_ANALYZE_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    LAST_AUTOANALYZE_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    VACUUM_COUNT_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_COUNT_FIELD_NUMBER: _ClassVar[int]
    ANALYZE_COUNT_FIELD_NUMBER: _ClassVar[int]
    AUTOANALYZE_COUNT_FIELD_NUMBER: _ClassVar[int]
    FROZEN_XID_AGE_FIELD_NUMBER: _ClassVar[int]
    N_MOD_SINCE_ANALYZE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    parent_schema: str
    parent_relation: str
    seq_scan: int
    seq_tup_read: int
    idx_scan: int
    idx_tup_fetch: int
    n_tup_ins: int
    n_tup_upd: int
    n_tup_del: int
    n_tup_hot_upd: int
    n_live_tup: int
    n_dead_tup: int
    last_vacuum_unix_micros: int
    last_autovacuum_unix_micros: int
    last_analyze_unix_micros: int
    last_autoanalyze_unix_micros: int
    vacuum_count: int
    autovacuum_count: int
    analyze_count: int
    autoanalyze_count: int
    frozen_xid_age: int
    n_mod_since_analyze: int
    source_epoch: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., parent_schema: _Optional[str] = ..., parent_relation: _Optional[str] = ..., seq_scan: _Optional[int] = ..., seq_tup_read: _Optional[int] = ..., idx_scan: _Optional[int] = ..., idx_tup_fetch: _Optional[int] = ..., n_tup_ins: _Optional[int] = ..., n_tup_upd: _Optional[int] = ..., n_tup_del: _Optional[int] = ..., n_tup_hot_upd: _Optional[int] = ..., n_live_tup: _Optional[int] = ..., n_dead_tup: _Optional[int] = ..., last_vacuum_unix_micros: _Optional[int] = ..., last_autovacuum_unix_micros: _Optional[int] = ..., last_analyze_unix_micros: _Optional[int] = ..., last_autoanalyze_unix_micros: _Optional[int] = ..., vacuum_count: _Optional[int] = ..., autovacuum_count: _Optional[int] = ..., analyze_count: _Optional[int] = ..., autoanalyze_count: _Optional[int] = ..., frozen_xid_age: _Optional[int] = ..., n_mod_since_analyze: _Optional[int] = ..., source_epoch: _Optional[int] = ...) -> None: ...

class DatabaseSizeSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "size_bytes")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    size_bytes: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., size_bytes: _Optional[int] = ...) -> None: ...

class RelationSizeSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "relation", "total_bytes", "heap_bytes", "toast_bytes", "indexes_bytes", "catalog_tuples", "catalog_pages", "all_visible_pages", "parent_schema", "parent_relation")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    HEAP_BYTES_FIELD_NUMBER: _ClassVar[int]
    TOAST_BYTES_FIELD_NUMBER: _ClassVar[int]
    INDEXES_BYTES_FIELD_NUMBER: _ClassVar[int]
    CATALOG_TUPLES_FIELD_NUMBER: _ClassVar[int]
    CATALOG_PAGES_FIELD_NUMBER: _ClassVar[int]
    ALL_VISIBLE_PAGES_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_RELATION_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    total_bytes: int
    heap_bytes: int
    toast_bytes: int
    indexes_bytes: int
    catalog_tuples: float
    catalog_pages: int
    all_visible_pages: int
    parent_schema: str
    parent_relation: str
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., total_bytes: _Optional[int] = ..., heap_bytes: _Optional[int] = ..., toast_bytes: _Optional[int] = ..., indexes_bytes: _Optional[int] = ..., catalog_tuples: _Optional[float] = ..., catalog_pages: _Optional[int] = ..., all_visible_pages: _Optional[int] = ..., parent_schema: _Optional[str] = ..., parent_relation: _Optional[str] = ...) -> None: ...

class IndexSizeSnapshot(_message.Message):
    __slots__ = ("index_oid", "build_in_progress", "sampled_at_unix_micros", "database", "schema", "relation", "index_name", "size_bytes", "is_unique", "is_primary", "is_valid", "parent_schema", "parent_relation", "parent_index_name")
    INDEX_OID_FIELD_NUMBER: _ClassVar[int]
    BUILD_IN_PROGRESS_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    INDEX_NAME_FIELD_NUMBER: _ClassVar[int]
    SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    IS_UNIQUE_FIELD_NUMBER: _ClassVar[int]
    IS_PRIMARY_FIELD_NUMBER: _ClassVar[int]
    IS_VALID_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_RELATION_FIELD_NUMBER: _ClassVar[int]
    PARENT_INDEX_NAME_FIELD_NUMBER: _ClassVar[int]
    index_oid: int
    build_in_progress: bool
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    index_name: str
    size_bytes: int
    is_unique: bool
    is_primary: bool
    is_valid: bool
    parent_schema: str
    parent_relation: str
    parent_index_name: str
    def __init__(self, index_oid: _Optional[int] = ..., build_in_progress: _Optional[bool] = ..., sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., index_name: _Optional[str] = ..., size_bytes: _Optional[int] = ..., is_unique: _Optional[bool] = ..., is_primary: _Optional[bool] = ..., is_valid: _Optional[bool] = ..., parent_schema: _Optional[str] = ..., parent_relation: _Optional[str] = ..., parent_index_name: _Optional[str] = ...) -> None: ...

class TableColumn(_message.Message):
    __slots__ = ("ordinal", "name", "data_type", "nullable", "default_expr", "comment", "not_null_unvalidated", "identity", "generated", "collation")
    ORDINAL_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DATA_TYPE_FIELD_NUMBER: _ClassVar[int]
    NULLABLE_FIELD_NUMBER: _ClassVar[int]
    DEFAULT_EXPR_FIELD_NUMBER: _ClassVar[int]
    COMMENT_FIELD_NUMBER: _ClassVar[int]
    NOT_NULL_UNVALIDATED_FIELD_NUMBER: _ClassVar[int]
    IDENTITY_FIELD_NUMBER: _ClassVar[int]
    GENERATED_FIELD_NUMBER: _ClassVar[int]
    COLLATION_FIELD_NUMBER: _ClassVar[int]
    ordinal: int
    name: str
    data_type: str
    nullable: bool
    default_expr: str
    comment: str
    not_null_unvalidated: bool
    identity: str
    generated: str
    collation: str
    def __init__(self, ordinal: _Optional[int] = ..., name: _Optional[str] = ..., data_type: _Optional[str] = ..., nullable: _Optional[bool] = ..., default_expr: _Optional[str] = ..., comment: _Optional[str] = ..., not_null_unvalidated: _Optional[bool] = ..., identity: _Optional[str] = ..., generated: _Optional[str] = ..., collation: _Optional[str] = ...) -> None: ...

class TableIndexDef(_message.Message):
    __slots__ = ("index_name", "definition", "is_unique", "is_primary", "is_valid", "method", "columns", "key_columns", "is_exclusion", "is_immediate", "constraint_backed", "parent_schema", "parent_index", "referenced_by_fk", "attribute_names", "tablespace_options", "has_tablespace", "index_oid", "exclusion_definition")
    INDEX_NAME_FIELD_NUMBER: _ClassVar[int]
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    IS_UNIQUE_FIELD_NUMBER: _ClassVar[int]
    IS_PRIMARY_FIELD_NUMBER: _ClassVar[int]
    IS_VALID_FIELD_NUMBER: _ClassVar[int]
    METHOD_FIELD_NUMBER: _ClassVar[int]
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    KEY_COLUMNS_FIELD_NUMBER: _ClassVar[int]
    IS_EXCLUSION_FIELD_NUMBER: _ClassVar[int]
    IS_IMMEDIATE_FIELD_NUMBER: _ClassVar[int]
    CONSTRAINT_BACKED_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_INDEX_FIELD_NUMBER: _ClassVar[int]
    REFERENCED_BY_FK_FIELD_NUMBER: _ClassVar[int]
    ATTRIBUTE_NAMES_FIELD_NUMBER: _ClassVar[int]
    TABLESPACE_OPTIONS_FIELD_NUMBER: _ClassVar[int]
    HAS_TABLESPACE_FIELD_NUMBER: _ClassVar[int]
    INDEX_OID_FIELD_NUMBER: _ClassVar[int]
    EXCLUSION_DEFINITION_FIELD_NUMBER: _ClassVar[int]
    index_name: str
    definition: str
    is_unique: bool
    is_primary: bool
    is_valid: bool
    method: str
    columns: _containers.RepeatedScalarFieldContainer[str]
    key_columns: _containers.RepeatedScalarFieldContainer[str]
    is_exclusion: bool
    is_immediate: bool
    constraint_backed: bool
    parent_schema: str
    parent_index: str
    referenced_by_fk: bool
    attribute_names: _containers.RepeatedScalarFieldContainer[str]
    tablespace_options: _containers.RepeatedScalarFieldContainer[str]
    has_tablespace: bool
    index_oid: int
    exclusion_definition: str
    def __init__(self, index_name: _Optional[str] = ..., definition: _Optional[str] = ..., is_unique: _Optional[bool] = ..., is_primary: _Optional[bool] = ..., is_valid: _Optional[bool] = ..., method: _Optional[str] = ..., columns: _Optional[_Iterable[str]] = ..., key_columns: _Optional[_Iterable[str]] = ..., is_exclusion: _Optional[bool] = ..., is_immediate: _Optional[bool] = ..., constraint_backed: _Optional[bool] = ..., parent_schema: _Optional[str] = ..., parent_index: _Optional[str] = ..., referenced_by_fk: _Optional[bool] = ..., attribute_names: _Optional[_Iterable[str]] = ..., tablespace_options: _Optional[_Iterable[str]] = ..., has_tablespace: _Optional[bool] = ..., index_oid: _Optional[int] = ..., exclusion_definition: _Optional[str] = ...) -> None: ...

class TablePartitionChild(_message.Message):
    __slots__ = ("schema", "relation", "bounds")
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    BOUNDS_FIELD_NUMBER: _ClassVar[int]
    schema: str
    relation: str
    bounds: str
    def __init__(self, schema: _Optional[str] = ..., relation: _Optional[str] = ..., bounds: _Optional[str] = ...) -> None: ...

class TableCheckDef(_message.Message):
    __slots__ = ("name", "expression", "validated", "no_inherit")
    NAME_FIELD_NUMBER: _ClassVar[int]
    EXPRESSION_FIELD_NUMBER: _ClassVar[int]
    VALIDATED_FIELD_NUMBER: _ClassVar[int]
    NO_INHERIT_FIELD_NUMBER: _ClassVar[int]
    name: str
    expression: str
    validated: bool
    no_inherit: bool
    def __init__(self, name: _Optional[str] = ..., expression: _Optional[str] = ..., validated: _Optional[bool] = ..., no_inherit: _Optional[bool] = ...) -> None: ...

class RelationSchemaSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "relation", "table_comment", "is_partitioned", "partition_strategy", "partition_key", "partition_of_schema", "partition_of_relation", "partition_bounds", "columns", "indexes", "partitions", "foreign_keys", "frozen_xid_age", "autovacuum_vacuum_threshold", "autovacuum_vacuum_scale_factor", "autovacuum_analyze_threshold", "autovacuum_analyze_scale_factor", "autovacuum_freeze_max_age", "autovacuum_vacuum_max_threshold", "autovacuum_enabled", "is_hypertable", "planner_limitations", "database_collation", "checks", "checks_incomplete", "relation_options", "access_method", "partition_definition", "rewrite_rules", "database_tablespace_options", "tablespace_options", "has_tablespace", "unmodeled_schemas")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    TABLE_COMMENT_FIELD_NUMBER: _ClassVar[int]
    IS_PARTITIONED_FIELD_NUMBER: _ClassVar[int]
    PARTITION_STRATEGY_FIELD_NUMBER: _ClassVar[int]
    PARTITION_KEY_FIELD_NUMBER: _ClassVar[int]
    PARTITION_OF_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARTITION_OF_RELATION_FIELD_NUMBER: _ClassVar[int]
    PARTITION_BOUNDS_FIELD_NUMBER: _ClassVar[int]
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    INDEXES_FIELD_NUMBER: _ClassVar[int]
    PARTITIONS_FIELD_NUMBER: _ClassVar[int]
    FOREIGN_KEYS_FIELD_NUMBER: _ClassVar[int]
    FROZEN_XID_AGE_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_VACUUM_THRESHOLD_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_VACUUM_SCALE_FACTOR_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_ANALYZE_THRESHOLD_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_ANALYZE_SCALE_FACTOR_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_FREEZE_MAX_AGE_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_VACUUM_MAX_THRESHOLD_FIELD_NUMBER: _ClassVar[int]
    AUTOVACUUM_ENABLED_FIELD_NUMBER: _ClassVar[int]
    IS_HYPERTABLE_FIELD_NUMBER: _ClassVar[int]
    PLANNER_LIMITATIONS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_COLLATION_FIELD_NUMBER: _ClassVar[int]
    CHECKS_FIELD_NUMBER: _ClassVar[int]
    CHECKS_INCOMPLETE_FIELD_NUMBER: _ClassVar[int]
    RELATION_OPTIONS_FIELD_NUMBER: _ClassVar[int]
    ACCESS_METHOD_FIELD_NUMBER: _ClassVar[int]
    PARTITION_DEFINITION_FIELD_NUMBER: _ClassVar[int]
    REWRITE_RULES_FIELD_NUMBER: _ClassVar[int]
    DATABASE_TABLESPACE_OPTIONS_FIELD_NUMBER: _ClassVar[int]
    TABLESPACE_OPTIONS_FIELD_NUMBER: _ClassVar[int]
    HAS_TABLESPACE_FIELD_NUMBER: _ClassVar[int]
    UNMODELED_SCHEMAS_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    table_comment: str
    is_partitioned: bool
    partition_strategy: str
    partition_key: _containers.RepeatedScalarFieldContainer[str]
    partition_of_schema: str
    partition_of_relation: str
    partition_bounds: str
    columns: _containers.RepeatedCompositeFieldContainer[TableColumn]
    indexes: _containers.RepeatedCompositeFieldContainer[TableIndexDef]
    partitions: _containers.RepeatedCompositeFieldContainer[TablePartitionChild]
    foreign_keys: _containers.RepeatedCompositeFieldContainer[ForeignKeyDef]
    frozen_xid_age: int
    autovacuum_vacuum_threshold: int
    autovacuum_vacuum_scale_factor: float
    autovacuum_analyze_threshold: int
    autovacuum_analyze_scale_factor: float
    autovacuum_freeze_max_age: int
    autovacuum_vacuum_max_threshold: int
    autovacuum_enabled: bool
    is_hypertable: bool
    planner_limitations: _containers.RepeatedScalarFieldContainer[str]
    database_collation: str
    checks: _containers.RepeatedCompositeFieldContainer[TableCheckDef]
    checks_incomplete: bool
    relation_options: _containers.RepeatedScalarFieldContainer[str]
    access_method: str
    partition_definition: str
    rewrite_rules: _containers.RepeatedScalarFieldContainer[str]
    database_tablespace_options: _containers.RepeatedScalarFieldContainer[str]
    tablespace_options: _containers.RepeatedScalarFieldContainer[str]
    has_tablespace: bool
    unmodeled_schemas: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., table_comment: _Optional[str] = ..., is_partitioned: _Optional[bool] = ..., partition_strategy: _Optional[str] = ..., partition_key: _Optional[_Iterable[str]] = ..., partition_of_schema: _Optional[str] = ..., partition_of_relation: _Optional[str] = ..., partition_bounds: _Optional[str] = ..., columns: _Optional[_Iterable[_Union[TableColumn, _Mapping]]] = ..., indexes: _Optional[_Iterable[_Union[TableIndexDef, _Mapping]]] = ..., partitions: _Optional[_Iterable[_Union[TablePartitionChild, _Mapping]]] = ..., foreign_keys: _Optional[_Iterable[_Union[ForeignKeyDef, _Mapping]]] = ..., frozen_xid_age: _Optional[int] = ..., autovacuum_vacuum_threshold: _Optional[int] = ..., autovacuum_vacuum_scale_factor: _Optional[float] = ..., autovacuum_analyze_threshold: _Optional[int] = ..., autovacuum_analyze_scale_factor: _Optional[float] = ..., autovacuum_freeze_max_age: _Optional[int] = ..., autovacuum_vacuum_max_threshold: _Optional[int] = ..., autovacuum_enabled: _Optional[bool] = ..., is_hypertable: _Optional[bool] = ..., planner_limitations: _Optional[_Iterable[str]] = ..., database_collation: _Optional[str] = ..., checks: _Optional[_Iterable[_Union[TableCheckDef, _Mapping]]] = ..., checks_incomplete: _Optional[bool] = ..., relation_options: _Optional[_Iterable[str]] = ..., access_method: _Optional[str] = ..., partition_definition: _Optional[str] = ..., rewrite_rules: _Optional[_Iterable[str]] = ..., database_tablespace_options: _Optional[_Iterable[str]] = ..., tablespace_options: _Optional[_Iterable[str]] = ..., has_tablespace: _Optional[bool] = ..., unmodeled_schemas: _Optional[_Iterable[str]] = ...) -> None: ...

class ForeignKeyDef(_message.Message):
    __slots__ = ("name", "columns", "ref_schema", "ref_relation", "inherited", "ref_columns", "not_enforced", "ref_index")
    NAME_FIELD_NUMBER: _ClassVar[int]
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    REF_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    REF_RELATION_FIELD_NUMBER: _ClassVar[int]
    INHERITED_FIELD_NUMBER: _ClassVar[int]
    REF_COLUMNS_FIELD_NUMBER: _ClassVar[int]
    NOT_ENFORCED_FIELD_NUMBER: _ClassVar[int]
    REF_INDEX_FIELD_NUMBER: _ClassVar[int]
    name: str
    columns: _containers.RepeatedScalarFieldContainer[str]
    ref_schema: str
    ref_relation: str
    inherited: bool
    ref_columns: _containers.RepeatedScalarFieldContainer[str]
    not_enforced: bool
    ref_index: str
    def __init__(self, name: _Optional[str] = ..., columns: _Optional[_Iterable[str]] = ..., ref_schema: _Optional[str] = ..., ref_relation: _Optional[str] = ..., inherited: _Optional[bool] = ..., ref_columns: _Optional[_Iterable[str]] = ..., not_enforced: _Optional[bool] = ..., ref_index: _Optional[str] = ...) -> None: ...

class ColumnStat(_message.Message):
    __slots__ = ("name", "inherited", "null_frac", "avg_width", "n_distinct", "correlation", "has_correlation")
    NAME_FIELD_NUMBER: _ClassVar[int]
    INHERITED_FIELD_NUMBER: _ClassVar[int]
    NULL_FRAC_FIELD_NUMBER: _ClassVar[int]
    AVG_WIDTH_FIELD_NUMBER: _ClassVar[int]
    N_DISTINCT_FIELD_NUMBER: _ClassVar[int]
    CORRELATION_FIELD_NUMBER: _ClassVar[int]
    HAS_CORRELATION_FIELD_NUMBER: _ClassVar[int]
    name: str
    inherited: bool
    null_frac: float
    avg_width: int
    n_distinct: float
    correlation: float
    has_correlation: bool
    def __init__(self, name: _Optional[str] = ..., inherited: _Optional[bool] = ..., null_frac: _Optional[float] = ..., avg_width: _Optional[int] = ..., n_distinct: _Optional[float] = ..., correlation: _Optional[float] = ..., has_correlation: _Optional[bool] = ...) -> None: ...

class DistinctCount(_message.Message):
    __slots__ = ("columns", "count")
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    COUNT_FIELD_NUMBER: _ClassVar[int]
    columns: _containers.RepeatedScalarFieldContainer[str]
    count: float
    def __init__(self, columns: _Optional[_Iterable[str]] = ..., count: _Optional[float] = ...) -> None: ...

class FunctionalDependency(_message.Message):
    __slots__ = ("determinants", "dependent", "degree")
    DETERMINANTS_FIELD_NUMBER: _ClassVar[int]
    DEPENDENT_FIELD_NUMBER: _ClassVar[int]
    DEGREE_FIELD_NUMBER: _ClassVar[int]
    determinants: _containers.RepeatedScalarFieldContainer[str]
    dependent: str
    degree: float
    def __init__(self, determinants: _Optional[_Iterable[str]] = ..., dependent: _Optional[str] = ..., degree: _Optional[float] = ...) -> None: ...

class ExtendedStatistics(_message.Message):
    __slots__ = ("columns", "inherited", "ndistinct", "dependencies")
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    INHERITED_FIELD_NUMBER: _ClassVar[int]
    NDISTINCT_FIELD_NUMBER: _ClassVar[int]
    DEPENDENCIES_FIELD_NUMBER: _ClassVar[int]
    columns: _containers.RepeatedScalarFieldContainer[str]
    inherited: bool
    ndistinct: _containers.RepeatedCompositeFieldContainer[DistinctCount]
    dependencies: _containers.RepeatedCompositeFieldContainer[FunctionalDependency]
    def __init__(self, columns: _Optional[_Iterable[str]] = ..., inherited: _Optional[bool] = ..., ndistinct: _Optional[_Iterable[_Union[DistinctCount, _Mapping]]] = ..., dependencies: _Optional[_Iterable[_Union[FunctionalDependency, _Mapping]]] = ...) -> None: ...

class ColumnStatsSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "relation", "columns", "extended_statistics", "extended_stats_via_helper", "index_oid", "via_helper")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    EXTENDED_STATISTICS_FIELD_NUMBER: _ClassVar[int]
    EXTENDED_STATS_VIA_HELPER_FIELD_NUMBER: _ClassVar[int]
    INDEX_OID_FIELD_NUMBER: _ClassVar[int]
    VIA_HELPER_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    columns: _containers.RepeatedCompositeFieldContainer[ColumnStat]
    extended_statistics: _containers.RepeatedCompositeFieldContainer[ExtendedStatistics]
    extended_stats_via_helper: bool
    index_oid: int
    via_helper: bool
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., columns: _Optional[_Iterable[_Union[ColumnStat, _Mapping]]] = ..., extended_statistics: _Optional[_Iterable[_Union[ExtendedStatistics, _Mapping]]] = ..., extended_stats_via_helper: _Optional[bool] = ..., index_oid: _Optional[int] = ..., via_helper: _Optional[bool] = ...) -> None: ...

class IndexUsageSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "relation", "index_name", "idx_scan", "idx_tup_read", "idx_tup_fetch", "idx_blks_read", "idx_blks_hit", "parent_schema", "parent_relation", "parent_index_name", "source_epoch")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    INDEX_NAME_FIELD_NUMBER: _ClassVar[int]
    IDX_SCAN_FIELD_NUMBER: _ClassVar[int]
    IDX_TUP_READ_FIELD_NUMBER: _ClassVar[int]
    IDX_TUP_FETCH_FIELD_NUMBER: _ClassVar[int]
    IDX_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    IDX_BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_RELATION_FIELD_NUMBER: _ClassVar[int]
    PARENT_INDEX_NAME_FIELD_NUMBER: _ClassVar[int]
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    index_name: str
    idx_scan: int
    idx_tup_read: int
    idx_tup_fetch: int
    idx_blks_read: int
    idx_blks_hit: int
    parent_schema: str
    parent_relation: str
    parent_index_name: str
    source_epoch: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., index_name: _Optional[str] = ..., idx_scan: _Optional[int] = ..., idx_tup_read: _Optional[int] = ..., idx_tup_fetch: _Optional[int] = ..., idx_blks_read: _Optional[int] = ..., idx_blks_hit: _Optional[int] = ..., parent_schema: _Optional[str] = ..., parent_relation: _Optional[str] = ..., parent_index_name: _Optional[str] = ..., source_epoch: _Optional[int] = ...) -> None: ...

class TableIoSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "relation", "heap_blks_read", "heap_blks_hit", "idx_blks_read", "idx_blks_hit", "toast_blks_read", "toast_blks_hit", "tidx_blks_read", "tidx_blks_hit", "parent_schema", "parent_relation", "source_epoch")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    HEAP_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    HEAP_BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    IDX_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    IDX_BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    TOAST_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    TOAST_BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    TIDX_BLKS_READ_FIELD_NUMBER: _ClassVar[int]
    TIDX_BLKS_HIT_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_RELATION_FIELD_NUMBER: _ClassVar[int]
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    relation: str
    heap_blks_read: int
    heap_blks_hit: int
    idx_blks_read: int
    idx_blks_hit: int
    toast_blks_read: int
    toast_blks_hit: int
    tidx_blks_read: int
    tidx_blks_hit: int
    parent_schema: str
    parent_relation: str
    source_epoch: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., heap_blks_read: _Optional[int] = ..., heap_blks_hit: _Optional[int] = ..., idx_blks_read: _Optional[int] = ..., idx_blks_hit: _Optional[int] = ..., toast_blks_read: _Optional[int] = ..., toast_blks_hit: _Optional[int] = ..., tidx_blks_read: _Optional[int] = ..., tidx_blks_hit: _Optional[int] = ..., parent_schema: _Optional[str] = ..., parent_relation: _Optional[str] = ..., source_epoch: _Optional[int] = ...) -> None: ...

class VacuumProgressSample(_message.Message):
    __slots__ = ("query_start_unix_micros", "sampled_at_unix_micros", "pid", "database", "schema", "relation", "phase", "heap_blks_total", "heap_blks_scanned", "heap_blks_vacuumed", "index_vacuum_count", "max_dead_tuples", "num_dead_tuples", "backend_start_unix_micros", "parent_schema", "parent_relation")
    QUERY_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    PID_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    PHASE_FIELD_NUMBER: _ClassVar[int]
    HEAP_BLKS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    HEAP_BLKS_SCANNED_FIELD_NUMBER: _ClassVar[int]
    HEAP_BLKS_VACUUMED_FIELD_NUMBER: _ClassVar[int]
    INDEX_VACUUM_COUNT_FIELD_NUMBER: _ClassVar[int]
    MAX_DEAD_TUPLES_FIELD_NUMBER: _ClassVar[int]
    NUM_DEAD_TUPLES_FIELD_NUMBER: _ClassVar[int]
    BACKEND_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    PARENT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PARENT_RELATION_FIELD_NUMBER: _ClassVar[int]
    query_start_unix_micros: int
    sampled_at_unix_micros: int
    pid: int
    database: str
    schema: str
    relation: str
    phase: str
    heap_blks_total: int
    heap_blks_scanned: int
    heap_blks_vacuumed: int
    index_vacuum_count: int
    max_dead_tuples: int
    num_dead_tuples: int
    backend_start_unix_micros: int
    parent_schema: str
    parent_relation: str
    def __init__(self, query_start_unix_micros: _Optional[int] = ..., sampled_at_unix_micros: _Optional[int] = ..., pid: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., phase: _Optional[str] = ..., heap_blks_total: _Optional[int] = ..., heap_blks_scanned: _Optional[int] = ..., heap_blks_vacuumed: _Optional[int] = ..., index_vacuum_count: _Optional[int] = ..., max_dead_tuples: _Optional[int] = ..., num_dead_tuples: _Optional[int] = ..., backend_start_unix_micros: _Optional[int] = ..., parent_schema: _Optional[str] = ..., parent_relation: _Optional[str] = ...) -> None: ...

class BgwriterSample(_message.Message):
    __slots__ = ("source_epoch", "sampled_at_unix_micros", "stats_reset_unix_micros", "checkpoints_timed", "checkpoints_req", "checkpoint_write_time_ms", "checkpoint_sync_time_ms", "buffers_checkpoint", "buffers_clean", "maxwritten_clean", "buffers_backend", "buffers_backend_fsync", "buffers_alloc")
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATS_RESET_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINTS_TIMED_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINTS_REQ_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_WRITE_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_SYNC_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    BUFFERS_CHECKPOINT_FIELD_NUMBER: _ClassVar[int]
    BUFFERS_CLEAN_FIELD_NUMBER: _ClassVar[int]
    MAXWRITTEN_CLEAN_FIELD_NUMBER: _ClassVar[int]
    BUFFERS_BACKEND_FIELD_NUMBER: _ClassVar[int]
    BUFFERS_BACKEND_FSYNC_FIELD_NUMBER: _ClassVar[int]
    BUFFERS_ALLOC_FIELD_NUMBER: _ClassVar[int]
    source_epoch: int
    sampled_at_unix_micros: int
    stats_reset_unix_micros: int
    checkpoints_timed: int
    checkpoints_req: int
    checkpoint_write_time_ms: float
    checkpoint_sync_time_ms: float
    buffers_checkpoint: int
    buffers_clean: int
    maxwritten_clean: int
    buffers_backend: int
    buffers_backend_fsync: int
    buffers_alloc: int
    def __init__(self, source_epoch: _Optional[int] = ..., sampled_at_unix_micros: _Optional[int] = ..., stats_reset_unix_micros: _Optional[int] = ..., checkpoints_timed: _Optional[int] = ..., checkpoints_req: _Optional[int] = ..., checkpoint_write_time_ms: _Optional[float] = ..., checkpoint_sync_time_ms: _Optional[float] = ..., buffers_checkpoint: _Optional[int] = ..., buffers_clean: _Optional[int] = ..., maxwritten_clean: _Optional[int] = ..., buffers_backend: _Optional[int] = ..., buffers_backend_fsync: _Optional[int] = ..., buffers_alloc: _Optional[int] = ...) -> None: ...

class ReplicationSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "pid", "usename", "application_name", "client_addr", "state", "sync_state", "write_lag_bytes", "flush_lag_bytes", "replay_lag_bytes", "write_lag_ms", "flush_lag_ms", "replay_lag_ms", "sent_lsn", "write_lsn", "flush_lsn", "replay_lsn", "logical_sender", "slot_name")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    PID_FIELD_NUMBER: _ClassVar[int]
    USENAME_FIELD_NUMBER: _ClassVar[int]
    APPLICATION_NAME_FIELD_NUMBER: _ClassVar[int]
    CLIENT_ADDR_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    SYNC_STATE_FIELD_NUMBER: _ClassVar[int]
    WRITE_LAG_BYTES_FIELD_NUMBER: _ClassVar[int]
    FLUSH_LAG_BYTES_FIELD_NUMBER: _ClassVar[int]
    REPLAY_LAG_BYTES_FIELD_NUMBER: _ClassVar[int]
    WRITE_LAG_MS_FIELD_NUMBER: _ClassVar[int]
    FLUSH_LAG_MS_FIELD_NUMBER: _ClassVar[int]
    REPLAY_LAG_MS_FIELD_NUMBER: _ClassVar[int]
    SENT_LSN_FIELD_NUMBER: _ClassVar[int]
    WRITE_LSN_FIELD_NUMBER: _ClassVar[int]
    FLUSH_LSN_FIELD_NUMBER: _ClassVar[int]
    REPLAY_LSN_FIELD_NUMBER: _ClassVar[int]
    LOGICAL_SENDER_FIELD_NUMBER: _ClassVar[int]
    SLOT_NAME_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    pid: int
    usename: str
    application_name: str
    client_addr: str
    state: str
    sync_state: str
    write_lag_bytes: int
    flush_lag_bytes: int
    replay_lag_bytes: int
    write_lag_ms: float
    flush_lag_ms: float
    replay_lag_ms: float
    sent_lsn: str
    write_lsn: str
    flush_lsn: str
    replay_lsn: str
    logical_sender: bool
    slot_name: str
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., pid: _Optional[int] = ..., usename: _Optional[str] = ..., application_name: _Optional[str] = ..., client_addr: _Optional[str] = ..., state: _Optional[str] = ..., sync_state: _Optional[str] = ..., write_lag_bytes: _Optional[int] = ..., flush_lag_bytes: _Optional[int] = ..., replay_lag_bytes: _Optional[int] = ..., write_lag_ms: _Optional[float] = ..., flush_lag_ms: _Optional[float] = ..., replay_lag_ms: _Optional[float] = ..., sent_lsn: _Optional[str] = ..., write_lsn: _Optional[str] = ..., flush_lsn: _Optional[str] = ..., replay_lsn: _Optional[str] = ..., logical_sender: _Optional[bool] = ..., slot_name: _Optional[str] = ...) -> None: ...

class IoSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "backend_type", "object", "context", "reads", "writes", "writebacks", "extends", "hits", "evictions", "reuses", "fsyncs", "read_time_ms", "write_time_ms", "writeback_time_ms", "extend_time_ms", "fsync_time_ms", "source_epoch")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    BACKEND_TYPE_FIELD_NUMBER: _ClassVar[int]
    OBJECT_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    READS_FIELD_NUMBER: _ClassVar[int]
    WRITES_FIELD_NUMBER: _ClassVar[int]
    WRITEBACKS_FIELD_NUMBER: _ClassVar[int]
    EXTENDS_FIELD_NUMBER: _ClassVar[int]
    HITS_FIELD_NUMBER: _ClassVar[int]
    EVICTIONS_FIELD_NUMBER: _ClassVar[int]
    REUSES_FIELD_NUMBER: _ClassVar[int]
    FSYNCS_FIELD_NUMBER: _ClassVar[int]
    READ_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    WRITE_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    WRITEBACK_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    EXTEND_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    FSYNC_TIME_MS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    backend_type: str
    object: str
    context: str
    reads: int
    writes: int
    writebacks: int
    extends: int
    hits: int
    evictions: int
    reuses: int
    fsyncs: int
    read_time_ms: float
    write_time_ms: float
    writeback_time_ms: float
    extend_time_ms: float
    fsync_time_ms: float
    source_epoch: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., backend_type: _Optional[str] = ..., object: _Optional[str] = ..., context: _Optional[str] = ..., reads: _Optional[int] = ..., writes: _Optional[int] = ..., writebacks: _Optional[int] = ..., extends: _Optional[int] = ..., hits: _Optional[int] = ..., evictions: _Optional[int] = ..., reuses: _Optional[int] = ..., fsyncs: _Optional[int] = ..., read_time_ms: _Optional[float] = ..., write_time_ms: _Optional[float] = ..., writeback_time_ms: _Optional[float] = ..., extend_time_ms: _Optional[float] = ..., fsync_time_ms: _Optional[float] = ..., source_epoch: _Optional[int] = ...) -> None: ...

class LockSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "entries")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    ENTRIES_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    entries: _containers.RepeatedCompositeFieldContainer[LockEntry]
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., entries: _Optional[_Iterable[_Union[LockEntry, _Mapping]]] = ...) -> None: ...

class LockEntry(_message.Message):
    __slots__ = ("pid", "locktype", "database", "schema", "relation", "mode", "granted", "virtual_transaction", "wait_event_type", "wait_event", "blocking_pids")
    PID_FIELD_NUMBER: _ClassVar[int]
    LOCKTYPE_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    MODE_FIELD_NUMBER: _ClassVar[int]
    GRANTED_FIELD_NUMBER: _ClassVar[int]
    VIRTUAL_TRANSACTION_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    WAIT_EVENT_FIELD_NUMBER: _ClassVar[int]
    BLOCKING_PIDS_FIELD_NUMBER: _ClassVar[int]
    pid: int
    locktype: str
    database: str
    schema: str
    relation: str
    mode: str
    granted: bool
    virtual_transaction: str
    wait_event_type: str
    wait_event: str
    blocking_pids: _containers.RepeatedScalarFieldContainer[int]
    def __init__(self, pid: _Optional[int] = ..., locktype: _Optional[str] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., relation: _Optional[str] = ..., mode: _Optional[str] = ..., granted: _Optional[bool] = ..., virtual_transaction: _Optional[str] = ..., wait_event_type: _Optional[str] = ..., wait_event: _Optional[str] = ..., blocking_pids: _Optional[_Iterable[int]] = ...) -> None: ...

class ReplicationSlotSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "slot_name", "slot_type", "database", "active", "wal_status", "retained_wal_bytes", "safe_wal_size_bytes", "restart_lsn", "confirmed_flush_lsn", "conflicting", "failover", "invalidation_reason")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    SLOT_NAME_FIELD_NUMBER: _ClassVar[int]
    SLOT_TYPE_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    WAL_STATUS_FIELD_NUMBER: _ClassVar[int]
    RETAINED_WAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    SAFE_WAL_SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    RESTART_LSN_FIELD_NUMBER: _ClassVar[int]
    CONFIRMED_FLUSH_LSN_FIELD_NUMBER: _ClassVar[int]
    CONFLICTING_FIELD_NUMBER: _ClassVar[int]
    FAILOVER_FIELD_NUMBER: _ClassVar[int]
    INVALIDATION_REASON_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    slot_name: str
    slot_type: str
    database: str
    active: bool
    wal_status: str
    retained_wal_bytes: int
    safe_wal_size_bytes: int
    restart_lsn: str
    confirmed_flush_lsn: str
    conflicting: bool
    failover: bool
    invalidation_reason: str
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., slot_name: _Optional[str] = ..., slot_type: _Optional[str] = ..., database: _Optional[str] = ..., active: _Optional[bool] = ..., wal_status: _Optional[str] = ..., retained_wal_bytes: _Optional[int] = ..., safe_wal_size_bytes: _Optional[int] = ..., restart_lsn: _Optional[str] = ..., confirmed_flush_lsn: _Optional[str] = ..., conflicting: _Optional[bool] = ..., failover: _Optional[bool] = ..., invalidation_reason: _Optional[str] = ...) -> None: ...

class PublicationSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "pubname", "pubowner", "puballtables", "pubinsert", "pubupdate", "pubdelete", "pubtruncate", "pubviaroot", "tables")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    PUBNAME_FIELD_NUMBER: _ClassVar[int]
    PUBOWNER_FIELD_NUMBER: _ClassVar[int]
    PUBALLTABLES_FIELD_NUMBER: _ClassVar[int]
    PUBINSERT_FIELD_NUMBER: _ClassVar[int]
    PUBUPDATE_FIELD_NUMBER: _ClassVar[int]
    PUBDELETE_FIELD_NUMBER: _ClassVar[int]
    PUBTRUNCATE_FIELD_NUMBER: _ClassVar[int]
    PUBVIAROOT_FIELD_NUMBER: _ClassVar[int]
    TABLES_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    pubname: str
    pubowner: str
    puballtables: bool
    pubinsert: bool
    pubupdate: bool
    pubdelete: bool
    pubtruncate: bool
    pubviaroot: bool
    tables: _containers.RepeatedCompositeFieldContainer[PublicationTableRef]
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., pubname: _Optional[str] = ..., pubowner: _Optional[str] = ..., puballtables: _Optional[bool] = ..., pubinsert: _Optional[bool] = ..., pubupdate: _Optional[bool] = ..., pubdelete: _Optional[bool] = ..., pubtruncate: _Optional[bool] = ..., pubviaroot: _Optional[bool] = ..., tables: _Optional[_Iterable[_Union[PublicationTableRef, _Mapping]]] = ...) -> None: ...

class PublicationTableRef(_message.Message):
    __slots__ = ("schema_name", "relation")
    SCHEMA_NAME_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    schema_name: str
    relation: str
    def __init__(self, schema_name: _Optional[str] = ..., relation: _Optional[str] = ...) -> None: ...

class LogicalDecodingSample(_message.Message):
    __slots__ = ("source_epoch", "sampled_at_unix_micros", "slot_name", "spill_txns", "spill_count", "spill_bytes", "stream_txns", "stream_count", "stream_bytes", "total_txns", "total_bytes", "stats_reset_unix_micros")
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    SLOT_NAME_FIELD_NUMBER: _ClassVar[int]
    SPILL_TXNS_FIELD_NUMBER: _ClassVar[int]
    SPILL_COUNT_FIELD_NUMBER: _ClassVar[int]
    SPILL_BYTES_FIELD_NUMBER: _ClassVar[int]
    STREAM_TXNS_FIELD_NUMBER: _ClassVar[int]
    STREAM_COUNT_FIELD_NUMBER: _ClassVar[int]
    STREAM_BYTES_FIELD_NUMBER: _ClassVar[int]
    TOTAL_TXNS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    STATS_RESET_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    source_epoch: int
    sampled_at_unix_micros: int
    slot_name: str
    spill_txns: int
    spill_count: int
    spill_bytes: int
    stream_txns: int
    stream_count: int
    stream_bytes: int
    total_txns: int
    total_bytes: int
    stats_reset_unix_micros: int
    def __init__(self, source_epoch: _Optional[int] = ..., sampled_at_unix_micros: _Optional[int] = ..., slot_name: _Optional[str] = ..., spill_txns: _Optional[int] = ..., spill_count: _Optional[int] = ..., spill_bytes: _Optional[int] = ..., stream_txns: _Optional[int] = ..., stream_count: _Optional[int] = ..., stream_bytes: _Optional[int] = ..., total_txns: _Optional[int] = ..., total_bytes: _Optional[int] = ..., stats_reset_unix_micros: _Optional[int] = ...) -> None: ...

class ArchiverSample(_message.Message):
    __slots__ = ("source_epoch", "sampled_at_unix_micros", "archived_count", "failed_count", "last_archived_wal", "last_archived_time_unix_micros", "last_failed_wal", "last_failed_time_unix_micros", "stats_reset_unix_micros")
    SOURCE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    ARCHIVED_COUNT_FIELD_NUMBER: _ClassVar[int]
    FAILED_COUNT_FIELD_NUMBER: _ClassVar[int]
    LAST_ARCHIVED_WAL_FIELD_NUMBER: _ClassVar[int]
    LAST_ARCHIVED_TIME_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    LAST_FAILED_WAL_FIELD_NUMBER: _ClassVar[int]
    LAST_FAILED_TIME_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    STATS_RESET_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    source_epoch: int
    sampled_at_unix_micros: int
    archived_count: int
    failed_count: int
    last_archived_wal: str
    last_archived_time_unix_micros: int
    last_failed_wal: str
    last_failed_time_unix_micros: int
    stats_reset_unix_micros: int
    def __init__(self, source_epoch: _Optional[int] = ..., sampled_at_unix_micros: _Optional[int] = ..., archived_count: _Optional[int] = ..., failed_count: _Optional[int] = ..., last_archived_wal: _Optional[str] = ..., last_archived_time_unix_micros: _Optional[int] = ..., last_failed_wal: _Optional[str] = ..., last_failed_time_unix_micros: _Optional[int] = ..., stats_reset_unix_micros: _Optional[int] = ...) -> None: ...

class XminHorizonSample(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "oldest_xmin_age", "oldest_xmin_source", "oldest_xmin_holder", "backend_xmin_age", "replication_slot_xmin_age", "prepared_xact_xmin_age")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    OLDEST_XMIN_AGE_FIELD_NUMBER: _ClassVar[int]
    OLDEST_XMIN_SOURCE_FIELD_NUMBER: _ClassVar[int]
    OLDEST_XMIN_HOLDER_FIELD_NUMBER: _ClassVar[int]
    BACKEND_XMIN_AGE_FIELD_NUMBER: _ClassVar[int]
    REPLICATION_SLOT_XMIN_AGE_FIELD_NUMBER: _ClassVar[int]
    PREPARED_XACT_XMIN_AGE_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    oldest_xmin_age: int
    oldest_xmin_source: str
    oldest_xmin_holder: str
    backend_xmin_age: int
    replication_slot_xmin_age: int
    prepared_xact_xmin_age: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., oldest_xmin_age: _Optional[int] = ..., oldest_xmin_source: _Optional[str] = ..., oldest_xmin_holder: _Optional[str] = ..., backend_xmin_age: _Optional[int] = ..., replication_slot_xmin_age: _Optional[int] = ..., prepared_xact_xmin_age: _Optional[int] = ...) -> None: ...

class SettingsSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "settings")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    SETTINGS_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    settings: _containers.RepeatedCompositeFieldContainer[Setting]
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., settings: _Optional[_Iterable[_Union[Setting, _Mapping]]] = ...) -> None: ...

class Setting(_message.Message):
    __slots__ = ("pending_restart", "name", "value", "unit", "boot_val", "reset_val", "source", "short_desc", "category", "vartype", "max_val", "min_val")
    PENDING_RESTART_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    UNIT_FIELD_NUMBER: _ClassVar[int]
    BOOT_VAL_FIELD_NUMBER: _ClassVar[int]
    RESET_VAL_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    SHORT_DESC_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    VARTYPE_FIELD_NUMBER: _ClassVar[int]
    MAX_VAL_FIELD_NUMBER: _ClassVar[int]
    MIN_VAL_FIELD_NUMBER: _ClassVar[int]
    pending_restart: bool
    name: str
    value: str
    unit: str
    boot_val: str
    reset_val: str
    source: str
    short_desc: str
    category: str
    vartype: str
    max_val: str
    min_val: str
    def __init__(self, pending_restart: _Optional[bool] = ..., name: _Optional[str] = ..., value: _Optional[str] = ..., unit: _Optional[str] = ..., boot_val: _Optional[str] = ..., reset_val: _Optional[str] = ..., source: _Optional[str] = ..., short_desc: _Optional[str] = ..., category: _Optional[str] = ..., vartype: _Optional[str] = ..., max_val: _Optional[str] = ..., min_val: _Optional[str] = ...) -> None: ...

class ExtensionRow(_message.Message):
    __slots__ = ("database", "name", "schema", "version", "description")
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    database: str
    name: str
    schema: str
    version: str
    description: str
    def __init__(self, database: _Optional[str] = ..., name: _Optional[str] = ..., schema: _Optional[str] = ..., version: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class HypertableSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "schema", "hypertable", "num_dimensions", "num_chunks", "table_bytes", "index_bytes", "toast_bytes", "total_bytes", "compression_enabled", "num_compressed_chunks", "before_compression_total_bytes", "after_compression_total_bytes", "oldest_chunk_start_unix_micros", "newest_chunk_end_unix_micros")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_FIELD_NUMBER: _ClassVar[int]
    HYPERTABLE_FIELD_NUMBER: _ClassVar[int]
    NUM_DIMENSIONS_FIELD_NUMBER: _ClassVar[int]
    NUM_CHUNKS_FIELD_NUMBER: _ClassVar[int]
    TABLE_BYTES_FIELD_NUMBER: _ClassVar[int]
    INDEX_BYTES_FIELD_NUMBER: _ClassVar[int]
    TOAST_BYTES_FIELD_NUMBER: _ClassVar[int]
    TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    COMPRESSION_ENABLED_FIELD_NUMBER: _ClassVar[int]
    NUM_COMPRESSED_CHUNKS_FIELD_NUMBER: _ClassVar[int]
    BEFORE_COMPRESSION_TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    AFTER_COMPRESSION_TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    OLDEST_CHUNK_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    NEWEST_CHUNK_END_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    schema: str
    hypertable: str
    num_dimensions: int
    num_chunks: int
    table_bytes: int
    index_bytes: int
    toast_bytes: int
    total_bytes: int
    compression_enabled: bool
    num_compressed_chunks: int
    before_compression_total_bytes: int
    after_compression_total_bytes: int
    oldest_chunk_start_unix_micros: int
    newest_chunk_end_unix_micros: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., schema: _Optional[str] = ..., hypertable: _Optional[str] = ..., num_dimensions: _Optional[int] = ..., num_chunks: _Optional[int] = ..., table_bytes: _Optional[int] = ..., index_bytes: _Optional[int] = ..., toast_bytes: _Optional[int] = ..., total_bytes: _Optional[int] = ..., compression_enabled: _Optional[bool] = ..., num_compressed_chunks: _Optional[int] = ..., before_compression_total_bytes: _Optional[int] = ..., after_compression_total_bytes: _Optional[int] = ..., oldest_chunk_start_unix_micros: _Optional[int] = ..., newest_chunk_end_unix_micros: _Optional[int] = ...) -> None: ...

class TimescaleJobStat(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "job_id", "application_name", "proc_schema", "proc_name", "hypertable_schema", "hypertable_name", "scheduled", "schedule_interval", "last_run_started_unix_micros", "last_run_finished_unix_micros", "last_run_status", "last_run_error_message", "total_runs", "total_successes", "total_failures", "next_start_unix_micros")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    APPLICATION_NAME_FIELD_NUMBER: _ClassVar[int]
    PROC_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    PROC_NAME_FIELD_NUMBER: _ClassVar[int]
    HYPERTABLE_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    HYPERTABLE_NAME_FIELD_NUMBER: _ClassVar[int]
    SCHEDULED_FIELD_NUMBER: _ClassVar[int]
    SCHEDULE_INTERVAL_FIELD_NUMBER: _ClassVar[int]
    LAST_RUN_STARTED_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    LAST_RUN_FINISHED_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    LAST_RUN_STATUS_FIELD_NUMBER: _ClassVar[int]
    LAST_RUN_ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    TOTAL_RUNS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_SUCCESSES_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FAILURES_FIELD_NUMBER: _ClassVar[int]
    NEXT_START_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    job_id: int
    application_name: str
    proc_schema: str
    proc_name: str
    hypertable_schema: str
    hypertable_name: str
    scheduled: bool
    schedule_interval: str
    last_run_started_unix_micros: int
    last_run_finished_unix_micros: int
    last_run_status: str
    last_run_error_message: str
    total_runs: int
    total_successes: int
    total_failures: int
    next_start_unix_micros: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., job_id: _Optional[int] = ..., application_name: _Optional[str] = ..., proc_schema: _Optional[str] = ..., proc_name: _Optional[str] = ..., hypertable_schema: _Optional[str] = ..., hypertable_name: _Optional[str] = ..., scheduled: _Optional[bool] = ..., schedule_interval: _Optional[str] = ..., last_run_started_unix_micros: _Optional[int] = ..., last_run_finished_unix_micros: _Optional[int] = ..., last_run_status: _Optional[str] = ..., last_run_error_message: _Optional[str] = ..., total_runs: _Optional[int] = ..., total_successes: _Optional[int] = ..., total_failures: _Optional[int] = ..., next_start_unix_micros: _Optional[int] = ...) -> None: ...

class ContinuousAggregateSnapshot(_message.Message):
    __slots__ = ("sampled_at_unix_micros", "database", "view_schema", "view_name", "materialization_hypertable_schema", "materialization_hypertable_name", "materialized_only", "finalized", "compression_enabled", "refresh_lag_micros")
    SAMPLED_AT_UNIX_MICROS_FIELD_NUMBER: _ClassVar[int]
    DATABASE_FIELD_NUMBER: _ClassVar[int]
    VIEW_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    VIEW_NAME_FIELD_NUMBER: _ClassVar[int]
    MATERIALIZATION_HYPERTABLE_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    MATERIALIZATION_HYPERTABLE_NAME_FIELD_NUMBER: _ClassVar[int]
    MATERIALIZED_ONLY_FIELD_NUMBER: _ClassVar[int]
    FINALIZED_FIELD_NUMBER: _ClassVar[int]
    COMPRESSION_ENABLED_FIELD_NUMBER: _ClassVar[int]
    REFRESH_LAG_MICROS_FIELD_NUMBER: _ClassVar[int]
    sampled_at_unix_micros: int
    database: str
    view_schema: str
    view_name: str
    materialization_hypertable_schema: str
    materialization_hypertable_name: str
    materialized_only: bool
    finalized: bool
    compression_enabled: bool
    refresh_lag_micros: int
    def __init__(self, sampled_at_unix_micros: _Optional[int] = ..., database: _Optional[str] = ..., view_schema: _Optional[str] = ..., view_name: _Optional[str] = ..., materialization_hypertable_schema: _Optional[str] = ..., materialization_hypertable_name: _Optional[str] = ..., materialized_only: _Optional[bool] = ..., finalized: _Optional[bool] = ..., compression_enabled: _Optional[bool] = ..., refresh_lag_micros: _Optional[int] = ...) -> None: ...
