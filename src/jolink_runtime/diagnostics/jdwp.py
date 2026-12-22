"""JDWP reply codes, not local exceptions or transport timeouts.

https://docs.oracle.com/en/java/javase/26/docs/specs/jdwp/jdwp-protocol.html
"""

_ERRORS = {
    10: ("INVALID_THREAD", "The thread ID is invalid."),
    11: ("INVALID_THREAD_GROUP", "The thread group ID is invalid."),
    12: ("INVALID_PRIORITY", "The thread priority is invalid."),
    13: ("THREAD_NOT_SUSPENDED", "The requested thread must be suspended first."),
    14: ("THREAD_SUSPENDED", "The thread is already suspended."),
    15: ("THREAD_NOT_ALIVE", "The thread is not alive."),
    20: ("INVALID_OBJECT", "The object ID is invalid or the object was collected."),
    21: ("INVALID_CLASS", "The class ID is invalid."),
    22: ("CLASS_NOT_PREPARED", "The class is not prepared yet."),
    23: ("INVALID_METHODID", "The method ID is invalid."),
    24: ("INVALID_LOCATION", "The code location is invalid."),
    25: ("INVALID_FIELDID", "The field ID is invalid."),
    30: ("INVALID_FRAMEID", "The stack frame ID is invalid."),
    31: ("NO_MORE_FRAMES", "There are no more stack frames."),
    32: ("OPAQUE_FRAME", "The JVM cannot perform this operation on this frame."),
    33: ("NOT_CURRENT_FRAME", "The selected frame is not current."),
    34: ("TYPE_MISMATCH", "The value has an incompatible type."),
    35: ("INVALID_SLOT", "The local variable slot is invalid."),
    40: ("DUPLICATE", "The requested item already exists."),
    41: ("NOT_FOUND", "The requested item was not found."),
    42: ("INVALID_MODULE", "The module ID is invalid."),
    50: ("INVALID_MONITOR", "The monitor is invalid."),
    51: ("NOT_MONITOR_OWNER", "The thread does not own this monitor."),
    52: ("INTERRUPT", "The operation was interrupted."),
    60: ("INVALID_CLASS_FORMAT", "The JVM could not parse the replacement class file."),
    61: ("CIRCULAR_CLASS_DEFINITION", "The class definition contains a circular dependency."),
    62: ("FAILS_VERIFICATION", "The JVM could not verify the class bytecode."),
    63: ("ADD_METHOD_NOT_IMPLEMENTED", "This JVM cannot add methods during HotSwap."),
    64: ("SCHEMA_CHANGE_NOT_IMPLEMENTED", "This class schema change (e.g. adding or removing fields) was rejected. Method-body HotSwap may still work."),
    65: ("INVALID_TYPESTATE", "The thread state is inconsistent."),
    66: ("HIERARCHY_CHANGE_NOT_IMPLEMENTED", "The superclass or implemented interfaces changed."),
    67: ("DELETE_METHOD_NOT_IMPLEMENTED", "This JVM cannot delete methods during HotSwap."),
    68: ("UNSUPPORTED_VERSION", "The class file version is unsupported."),
    69: ("NAMES_DONT_MATCH", "The class name differs from the original definition."),
    70: ("CLASS_MODIFIERS_CHANGE_NOT_IMPLEMENTED", "The class modifiers changed."),
    71: ("METHOD_MODIFIERS_CHANGE_NOT_IMPLEMENTED", "The method modifiers changed."),
    72: ("CLASS_ATTRIBUTE_CHANGE_NOT_IMPLEMENTED", "A restricted class attribute changed (nest, record or permitted subclasses)."),
    99: ("NOT_IMPLEMENTED", "The JVM does not implement this command."),
    100: ("NULL_POINTER", "A required pointer was null."),
    101: ("ABSENT_INFORMATION", "The requested debug information is absent."),
    102: ("INVALID_EVENT_TYPE", "The event type is invalid."),
    103: ("ILLEGAL_ARGUMENT", "A command argument is invalid."),
    110: ("OUT_OF_MEMORY", "The JVM ran out of memory."),
    111: ("ACCESS_DENIED", "Access to the requested operation was denied."),
    112: ("VM_DEAD", "The target JVM is not running."),
    113: ("INTERNAL", "The JVM reported an internal error."),
    115: ("UNATTACHED_THREAD", "The thread is not attached to the JVM."),
    500: ("INVALID_TAG", "The value tag is invalid."),
    502: ("ALREADY_INVOKING", "A method invocation is already in progress."),
    503: ("INVALID_INDEX", "The index is invalid."),
    504: ("INVALID_LENGTH", "The length is invalid."),
    506: ("INVALID_STRING", "The string is invalid."),
    507: ("INVALID_CLASS_LOADER", "The class loader ID is invalid."),
    508: ("INVALID_ARRAY", "The array ID is invalid."),
    509: ("TRANSPORT_LOAD", "The transport could not be loaded."),
    510: ("TRANSPORT_INIT", "The transport could not be initialized."),
    511: ("NATIVE_METHOD", "The method is native."),
    512: ("INVALID_COUNT", "The count is invalid."),
}


def jdwp_fields(code: int) -> dict:
    """Unknown VM extensions retain their number; never invent a protocol cause."""
    if code <= 0:
        return {}
    fields = {"jdwp_error_code": code}
    if entry := _ERRORS.get(code):
        fields.update(jdwp_error_name=entry[0], jdwp_error_reason=entry[1])
    return fields


def jdwp_label(code: int) -> str:
    """For nested value errors and warnings that only have a text representation."""
    entry = _ERRORS.get(code)
    return f"{code}: {entry[0]}" if entry else str(code)
