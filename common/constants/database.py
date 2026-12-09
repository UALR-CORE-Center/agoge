from enum import Enum


DATABASE_BASE_NAME = "agoge"
DATABASE_VERSION = "v1"
DATABASE_NAME = f"{DATABASE_BASE_NAME}-{DATABASE_VERSION}"
ADMIN_INFO_DOCUMENT = 'project'
LAB_FILES_DATABASE_NAME = 'agoge-lab-files'
LAB_FILES_SETTINGS_COLLECTION = 'settings'
LAB_FILES_STORAGE_DOCUMENT = 'storage'


class DatabaseTypes(Enum):
    firestore = 'firestore'


class DbOperationTypes(Enum):
    GET = 'get'
    SET = 'set'
    UPDATE = 'update'
    DELETE = 'delete'


class DbFilterTypes(Enum):
    WHERE = 0,
    OR = 1
    AND = 2


class DbOperators(Enum):
    IN = "in"
    NOT_IN = 'not-in'
    LESS_THAN = '<'
    LESS_THAN_EQ = '<='
    GREATER_THAN = '>'
    GREATER_THAN_EQ = '>='
    NOT_EQUAL = '!='
    EQUAL = '=='
    ARRAY_CONTAINS = 'array_contains'
    ARRAY_CONTAINS_ANY = 'array_contains_any'


class DbCollections(str, Enum):
    ADMIN_INFO = 'admin-info'
    AI_USAGE = 'ai-usage'
    CLASSROOM = 'classroom'
    FIXED_ARENA = 'fixed-arena'
    FIXED_ARENA_CLASS = 'fixed-arena-class'
    FIXED_ARENA_WORKSPACE = 'fixed-arena-workspace'
    CATALOG = 'catalog'
    UNIT = 'unit'
    WORKOUT = 'workout'
    WORKOUT_RUNTIME = 'workout-runtime'
    BUILD_INCIDENT = 'build-incident'
    BUILD_EVENT = 'build-event'
    BUILD_QUOTA_HOLD = 'build-quota-hold'
    WEBXR='web-xr'
    SERVER = 'agoge-server'
    SPECIFICATION_EDITS = 'specification-edits'
    SNAPSHOTS = 'snapshots'
    CYBERARENA_ATTACK = 'agoge-attack'
    CYBERARENA_ATTACK_SPEC = 'agoge-attack-spec'
    IOT_DEVICE = 'agoge-iot-device'
    PUZZLE = 'agoge-puzzle'
    USERS = 'agoge-user'
    NVD_DATA = 'nvd_data'
    IMAGE = 'image'
    GOOGLE_IMAGES = 'google-images'
    GOOGLE_IMAGE_UPDATES = 'google-image-updates'
    UPDATES = 'agoge-updates'
    INSTRUCTIONS = 'instructions'
    LLM_AGENT = 'llm_agent'
    RUBRIC = 'rubric'
    PROJECT_INFO = 'project-info'
    WIREGUARD_ENDPOINT = 'wireguard-endpoint'
    WIREGUARD_ENDPOINT_CLAIM = 'wireguard-endpoint-claim'
    WIREGUARD_ENDPOINT_CURSOR = 'wireguard-endpoint-cursor'
    WIREGUARD_KIT = 'wireguard-kit'
    WIREGUARD_LEASE = 'wireguard-lease'
    DIGITAL_TWIN_SESSION = 'digital-twin-session'
    DIGITAL_TWIN_CONNECTION = 'digital-twin-connection'
    DIGITAL_TWIN_JOIN_LIMIT = 'digital-twin-join-limit'
    CTF = 'agoge-ctf'
    CTF_BOARD = 'agoge-ctf-board'
    CTF_DIGEST = 'agoge-ctf-digest'
    CTF_RATE_LIMIT = 'agoge-ctf-rate-limit'
    CTF_SUBMISSION = 'agoge-ctf-submission'
    CTF_LOG = 'agoge-ctf-log'
    NESTED_OS_CATALOG = 'nested-os-catalog'
    NESTED_MEDIA = 'nested-media'
    LAB_FILES = 'lab-files'
    LAB_FILE_COPIES = 'lab-file-copies'
