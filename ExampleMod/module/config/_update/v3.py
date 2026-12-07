"""Move the submarine distance to the names of the current options and retire
the enemy priority weights, which the model no longer ranks the same way."""


def update_main_submarine(Main_Submarine: dict) -> None:
    """
    DistanceToBoss used to be the number of grids to the boss, the options are
    named now.

    Args:
        Main_Submarine (dict): Stored row of Main.Submarine
    """
    distance = Main_Submarine.get('DistanceToBoss')
    if isinstance(distance, int):
        Main_Submarine['DistanceToBoss'] = {1: '1_grid_to_boss', 2: '2_grid_to_boss'}.get(
            distance, '2_grid_to_boss')


def update_main_enemy_priority(Main_EnemyPriority: dict) -> None:
    """
    The enemy scale weights were rebalanced: an old weight is not comparable
    with a new one, so the row is dropped and the group falls back to its
    default. Clearing the row deletes it, it does not store an empty map.

    Args:
        Main_EnemyPriority (dict): Stored row of Main.EnemyPriority
    """
    Main_EnemyPriority.clear()
