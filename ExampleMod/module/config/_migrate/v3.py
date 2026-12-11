"""Move the submarine distance to the names of the current options and retire
the enemy priority weights, which the model no longer ranks the same way."""


def migrate_main_submarine(Main_Submarine: dict) -> None:
    """
    DistanceToBoss used to be the number of grids to the boss, the options are
    named now.

    Args:
        Main_Submarine (dict): Stored row of Main.Submarine
    """
    distance = Main_Submarine.get('DistanceToBoss')
    if isinstance(distance, int):
        if distance == 1:
            Main_Submarine['DistanceToBoss'] = '1_grid_to_boss'
        else:
            # '2_grid_to_boss' is the default of the field: deleting the key is
            # the stored form of the setting, and it is the row a store would
            # keep. Writing the default instead leaves a key that a store
            # between two releases drops, so the next version would see a
            # different row depending on how the user upgraded
            Main_Submarine.pop('DistanceToBoss', None)


def migrate_main_enemy_priority(Main_EnemyPriority: dict) -> None:
    """
    The enemy scale weights were rebalanced: an old weight is not comparable
    with a new one, so the row is cleared and the group falls back to its
    default. Clearing stores the empty map, which every reader treats as
    "every arg at its default"; the row itself is not deleted.

    Args:
        Main_EnemyPriority (dict): Stored row of Main.EnemyPriority
    """
    Main_EnemyPriority.clear()
