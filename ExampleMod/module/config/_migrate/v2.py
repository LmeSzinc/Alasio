"""Bring two values of old configs back into the range the model accepts."""


def _clamp(value, low, high):
    """
    Unrelated helper, not a migration function: it does not start with
    "migrate_", so the config generator ignores it.

    Args:
        value (int | float): Value to clamp
        low (int | float): Lower bound
        high (int | float): Upper bound

    Returns:
        int | float: The value, clamped into the bounds
    """
    return max(low, min(high, value))


def migrate_opsi_general(OpsiGeneral_OpsiGeneral: dict) -> None:
    """
    OilLimit used to accept any non-negative value, the model now requires the
    500~20000 of the range of the arg. An old 0 would be reset to the default on
    read, a value in the new range is kept as it is.

    Args:
        OpsiGeneral_OpsiGeneral (dict): Stored row of OpsiGeneral.OpsiGeneral
    """
    if 'OilLimit' in OpsiGeneral_OpsiGeneral:
        OpsiGeneral_OpsiGeneral['OilLimit'] = _clamp(OpsiGeneral_OpsiGeneral['OilLimit'], 500, 20000)


def migrate_main_stop_condition(Main_StopCondition: dict) -> None:
    """
    RunCount = -1 used to mean "run until the oil runs out", the field counts
    runs now and never holds a negative number.

    Args:
        Main_StopCondition (dict): Stored row of Main.StopCondition
    """
    if Main_StopCondition.get('RunCount', 0) < 0:
        # 0 is the default of the field: deleting the key is the stored form of
        # the setting, and it is the row a store would keep. Writing 0 instead
        # leaves a key that a store between two releases drops, so the next
        # version would see a different row depending on how the user upgraded
        Main_StopCondition.pop('RunCount', None)
