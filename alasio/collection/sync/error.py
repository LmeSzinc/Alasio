"""
Exceptions of collection image loading and WebP conversion.
"""


class CollectionImageError(Exception):
    """
    Base class of the errors raised by CollectionImage operations
    """
    pass


class ImageNotLoadedError(CollectionImageError, RuntimeError):
    """
    Raised when write() is called before load() or after release()
    """
    pass


class AnimatedImageError(CollectionImageError):
    """
    Raised when a multi-frame image is written without force
    """
    pass


class AnimatedGifError(AnimatedImageError):
    """
    Raised when an animated GIF is written without force
    """
    pass


class AnimatedWebpError(AnimatedImageError):
    """
    Raised when an animated WebP is written without force
    """
    pass


class IndexedColorError(CollectionImageError):
    """
    Raised when an indexed-color or palette image is written without force
    """
    pass


class LossyImageError(CollectionImageError):
    """
    Raised when a lossy JPEG or lossy WebP is written without force
    """
    pass


class ExtensionMismatchError(CollectionImageError):
    """
    Raised when the image file suffix does not match the content format
    """
    pass
