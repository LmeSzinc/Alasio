import os

import cv2
import imageio

from alasio.base.image.imfile import crop, image_channel
from alasio.ext.path.atomic import atomic_replace_tmp, to_tmp_file
from alasio.ext.path.calc import get_suffix
from alasio.ext.version import InvalidVersion, Version


def gif_load_imageio(file, area=None):
    """
    Load an image using imageio and drop alpha channel.
    Note that imageio methods are slower than opencv, you should use gif_load() in production

    Args:
        file (str):
        area (tuple):

    Returns:
        list[np.ndarray]: List of frames

    Raises:
        FileNotFoundError:
        ImageBroken:
    """
    frames = []
    for image in imageio.mimread(file):
        channel = image_channel(image)
        if area:
            if channel == 4:
                # RGBA
                image = crop(image, area, copy=False)
                image = cv2.cvtColor(image, cv2.COLOR_RGBA2RGB)
            else:
                image = crop(image, area, copy=True)
        else:
            if channel == 4:
                # RGBA
                image = cv2.cvtColor(image, cv2.COLOR_RGBA2RGB)
            else:
                pass

        frames.append(image)

    return frames


def _mimsave_duration(uri, ims, format=None, **kwargs):
    # since https://github.com/imageio/imageio/releases/tag/v2.21.3 mimsave(fps=...)
    # is not allowed, so the frame rate is converted to a frame duration
    fps = kwargs.pop('fps', None)
    if fps:
        kwargs['duration'] = 1000 / fps
    return imageio.mimsave(uri, ims, format=format, **kwargs)


try:
    _MIMSAVE_TAKES_FPS = Version(imageio.__version__) < Version('2.21.3')
except InvalidVersion:
    # a version string this project cannot read takes the converting call: it
    # passes no fps to imageio, the keyword the newer releases refuse
    _MIMSAVE_TAKES_FPS = False

mimsave = imageio.mimsave if _MIMSAVE_TAKES_FPS else _mimsave_duration


def gif_save_imageio(frames, file, fps=5):
    """
    Save an image using imageio
    Note that opencv is poor on writing GIF, this method is the only way to write GIF.

    Args:
        frames (list[np.ndarray]):
        file (str):
        fps (int | float):
    """
    ext = get_suffix(file).lower().lstrip('.')
    tmp = to_tmp_file(file)

    try:
        # Write temp file
        mimsave(tmp, frames, format=ext, fps=fps)
    except FileNotFoundError:
        pass
    else:
        atomic_replace_tmp(tmp, file)
        return

    # Create parent directory
    directory = os.path.dirname(file)
    if directory:
        os.makedirs(directory, exist_ok=True)
    # Write again
    mimsave(tmp, frames, format=ext, fps=fps)
    atomic_replace_tmp(tmp, file)
