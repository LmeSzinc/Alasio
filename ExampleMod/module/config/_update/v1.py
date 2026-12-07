"""Route the retired emotion mode to the mode that replaced it."""


def update_main_emotion(Main_Emotion: dict) -> None:
    """
    The old "ignore" mode was split in two: the value stored before the split
    keeps its own meaning, the one that also calculates, without touching the
    setting of the other one.

    Args:
        Main_Emotion (dict): Stored row of Main.Emotion
    """
    if Main_Emotion.get('Mode') == 'ignore':
        Main_Emotion['Mode'] = 'calculate_ignore'
