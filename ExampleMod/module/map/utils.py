"""
The area helpers the recognition modules use.

They are plain tuple arithmetic, the same as the game script `module/base/utils.py`
where the recognition modules take them from. They also accept the `Area` and
`Point` structs. The boundaries matter: `point_in_area` is open on both ends while
`area_in_area` is closed, the recognition matches areas right at the boundary of
an option.
"""
from alasio.base.op import Area, Point


def _area_xyxy(area):
    area = Area.new(area)
    return area.x1, area.y1, area.x2, area.y2


def _point_xy(point):
    point = Point.new(point)
    return point.x, point.y


def area_offset(area, offset):
    """
    Move an area.

    Args:
        area (tuple | Area): (upper_left_x, upper_left_y, bottom_right_x, bottom_right_y)
        offset (tuple): (x, y)

    Returns:
        tuple: The moved area
    """
    upper_left_x, upper_left_y, bottom_right_x, bottom_right_y = _area_xyxy(area)
    x, y = offset
    return upper_left_x + x, upper_left_y + y, bottom_right_x + x, bottom_right_y + y


def point_in_area(point, area, threshold=5):
    """
    Check if a point is inside an area, the ends of the area are excluded.

    Args:
        point (tuple | Point): (x, y)
        area (tuple | Area): (upper_left_x, upper_left_y, bottom_right_x, bottom_right_y)
        threshold (int): Allow the point to be outside the area

    Returns:
        bool:
    """
    x, y = _point_xy(point)
    ax1, ay1, ax2, ay2 = _area_xyxy(area)
    return ax1 - threshold < x < ax2 + threshold and ay1 - threshold < y < ay2 + threshold


def area_in_area(area1, area2, threshold=5):
    """
    Check if the first area is inside the second one, the ends are included.

    Args:
        area1 (tuple | Area): The area to check, (upper_left_x, upper_left_y, bottom_right_x, bottom_right_y)
        area2 (tuple | Area): The area to check against
        threshold (int): Allow the first area to exceed the second one

    Returns:
        bool:
    """
    xa1, ya1, xa2, ya2 = _area_xyxy(area1)
    xb1, yb1, xb2, yb2 = _area_xyxy(area2)
    return xb1 - threshold <= xa1 \
        and yb1 - threshold <= ya1 \
        and xa2 <= xb2 + threshold \
        and ya2 <= yb2 + threshold


def area_cross_area(area1, area2, threshold=5):
    """
    Check if two areas intersect. https://www.yiiven.cn/rect-is-intersection.html

    Args:
        area1 (tuple | Area): (upper_left_x, upper_left_y, bottom_right_x, bottom_right_y)
        area2 (tuple | Area): (upper_left_x, upper_left_y, bottom_right_x, bottom_right_y)
        threshold (int): Allow the areas to be apart

    Returns:
        bool:
    """
    xa1, ya1, xa2, ya2 = _area_xyxy(area1)
    xb1, yb1, xb2, yb2 = _area_xyxy(area2)
    return abs(xb2 + xb1 - xa2 - xa1) <= xa2 - xa1 + xb2 - xb1 + threshold * 2 \
        and abs(yb2 + yb1 - ya2 - ya1) <= ya2 - ya1 + yb2 - yb1 + threshold * 2
