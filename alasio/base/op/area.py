from typing import TYPE_CHECKING, Any, ClassVar, Generic, Type, TypeVar

from msgspec import Struct
from typing_extensions import Self

T = TypeVar('T', int, float)
P = TypeVar('P', bound='Point[Any]')
A = TypeVar('A', bound='Area[Any]')


class Point(Struct, Generic[T], frozen=True, array_like=True, cache_hash=True):
    if TYPE_CHECKING:
        x: T
        y: T
        # Class of the actual type, Point for Point and PointFloat for PointFloat
        PointClass: ClassVar[Type[Self]]
        # Class of area used by point, Area for Point and AreaFloat for PointFloat
        AreaClass: ClassVar[Type["Area[Any]"]]
    else:
        x: int
        y: int

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.PointClass = cls

    @classmethod
    def zero(cls: Type[P]) -> P:
        return cls(0, 0)

    @classmethod
    def one(cls: Type[P]) -> P:
        return cls(1, 1)

    @classmethod
    def new(cls, value: "Point[Any] | tuple") -> Self:
        """
        Create a Point from a tuple, or return an existing Point

        Args:
            value (Point | tuple): Point object or (x, y) tuple

        Returns:
            Point: The existing Point or a new Point
        """
        value_type = type(value)
        if value_type is cls:
            return value  # type: ignore
        if value_type is tuple:
            return cls(*value)  # type: ignore
        if isinstance(value, cls):
            return value  # type: ignore
        if isinstance(value, Point):
            return cls(value.x, value.y)
        return cls(*value)  # type: ignore

    def as_int(self, round_value=True) -> "Point":
        """
        Ensure X Y are integer
        """
        if round_value:
            return Point(int(round(self.x)), int(round(self.y)))
        return Point(int(self.x), int(self.y))

    def with_x(self, x: T) -> Self:
        """
        Set x
        """
        return self.PointClass(x, self.y)

    def with_y(self, y: T) -> Self:
        """
        Set y
        """
        return self.PointClass(self.x, y)

    def move(self, vector: "Point[Any] | tuple[T, T]") -> Self:
        """
        Move point
        """
        vector = self.PointClass.new(vector)
        return self.PointClass(self.x + vector.x, self.y + vector.y)

    def move_x(self, value: T) -> Self:
        """
        Move point along X axis
        """
        return self.PointClass(self.x + value, self.y)

    def move_y(self, value: T) -> Self:
        """
        Move point along Y axis
        """
        return self.PointClass(self.x, self.y + value)

    def __add__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            # point + point
            return self.PointClass(self.x + other.x, self.y + other.y)
        else:
            # point + number
            return self.PointClass(self.x + other, self.y + other)

    def __sub__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            return self.PointClass(self.x - other.x, self.y - other.y)
        else:
            return self.PointClass(self.x - other, self.y - other)

    def __mul__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            return self.PointClass(self.x * other.x, self.y * other.y)
        else:
            return self.PointClass(self.x * other, self.y * other)

    def __truediv__(self, other: "Point[Any] | float") -> "PointFloat":
        if isinstance(other, Point):
            return PointFloat(self.x / other.x, self.y / other.y)
        else:
            return PointFloat(self.x / other, self.y / other)

    def __floordiv__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            return self.PointClass(self.x // other.x, self.y // other.y)
        else:
            return self.PointClass(self.x // other, self.y // other)

    def __mod__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            return self.PointClass(self.x % other.x, self.y % other.y)
        else:
            return self.PointClass(self.x % other, self.y % other)

    def __neg__(self) -> Self:
        return self.PointClass(-self.x, -self.y)

    def __abs__(self) -> Self:
        return self.PointClass(self.x.__abs__(), self.y.__abs__())

    def __radd__(self, other: "Point[Any] | T") -> Self:
        return self.__add__(other)

    def __rsub__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            return self.PointClass(other.x - self.x, other.y - self.y)
        else:
            return self.PointClass(other - self.x, other - self.y)

    def __rmul__(self, other: "Point[Any] | T") -> Self:
        return self.__mul__(other)

    def __rtruediv__(self, other: "Point[Any] | float") -> "PointFloat":
        if isinstance(other, Point):
            return PointFloat(other.x / self.x, other.y / self.y)
        else:
            return PointFloat(other / self.x, other / self.y)

    def __rfloordiv__(self, other: "Point[Any] | T") -> Self:
        if isinstance(other, Point):
            return self.PointClass(other.x // self.x, other.y // self.y)
        else:
            return self.PointClass(other // self.x, other // self.y)

    def magnitude(self) -> float:
        """
        Calculate the magnitude (length) of the point vector
        """
        return (self.x ** 2 + self.y ** 2) ** 0.5

    def normalize(self) -> "PointFloat":
        """
        Return a normalized point (unit vector)
        """
        mag = self.magnitude()
        if mag == 0:
            return PointFloat(0.0, 0.0)
        return PointFloat(self.x / mag, self.y / mag)

    def dot(self, other: "Point[Any] | tuple[T, T]") -> float:
        """
        Dot product with another point
        """
        other = self.PointClass.new(other)
        return self.x * other.x + self.y * other.y

    def cross(self, other: "Point[Any] | tuple[T, T]") -> float:
        """
        2D cross product (returns scalar z-component)
        """
        other = self.PointClass.new(other)
        return self.x * other.y - self.y * other.x

    def is_in_screen(self, res: "tuple[int, int]") -> bool:
        """
        Check if the point is within (0, 0, resolution_x, resolution_y)
        """
        rx, ry = res
        return 0 <= self.x <= rx and 0 <= self.y <= ry

    def is_in_area(self, area: "Area[Any] | tuple[T, T, T, T]") -> bool:
        """
        Check if the point is within the area
        """
        area = self.AreaClass.new(area)
        return area.x1 <= self.x <= area.x2 and area.y1 <= self.y <= area.y2

    def limit_in_screen(self, res: "tuple[int, int]") -> Self:
        """
        Limit area within (0, 0, resolution_x, resolution_y)
        """
        px, py = self.x, self.y
        rx, ry = res
        if px < 0:
            px = 0
        if px > rx:
            px = rx
        if py < 0:
            py = 0
        if py > ry:
            py = ry
        return self.PointClass.new((px, py))

    def limit_in_area(self, area: "Area[Any] | tuple[T, T, T, T]") -> Self:
        """
        Limit point within area
        """
        area = self.AreaClass.new(area)
        px, py = self.x, self.y
        if px < area.x1:
            px = area.x1
        if px > area.x2:
            px = area.x2
        if py < area.y1:
            py = area.y1
        if py > area.y2:
            py = area.y2
        return self.PointClass(px, py)

    def distance_to(self, target: "Point[Any] | Area[Any]") -> float:
        """
        Euclidean distance to target
        For Area target, calculates distance to the closest point on the area
        """
        px, py = self.x, self.y
        if isinstance(target, Area):
            x1, y1, x2, y2 = target.x1, target.y1, target.x2, target.y2
            if px < x1:
                closest_x = x1
            elif px > x2:
                closest_x = x2
            else:
                closest_x = px
            if py < y1:
                closest_y = y1
            elif py > y2:
                closest_y = y2
            else:
                closest_y = py
            dx = px - closest_x
            dy = py - closest_y
            return (dx * dx + dy * dy) ** 0.5
        else:
            target = self.PointClass.new(target)
            tx, ty = target.x, target.y
            dx = px - tx
            dy = py - ty
            return (dx * dx + dy * dy) ** 0.5

    def distance_x_to(self, target: "Point[Any] | Area[Any]") -> "int | float":
        """
        X-axis distance to target
        For Area target, calculates X distance to the closest edge
        """
        px = self.x
        if isinstance(target, Area):
            if px < target.x1:
                return target.x1 - px
            elif px > target.x2:
                return px - target.x2
            else:
                return 0
        else:
            target = self.PointClass.new(target)
            dx = px - target.x
            if dx < 0:
                dx = -dx
            return dx

    def distance_y_to(self, target: "Point[Any] | Area[Any]") -> "int | float":
        """
        Y-axis distance to target
        For Area target, calculates Y distance to the closest edge
        """
        py = self.y
        if isinstance(target, Area):
            if py < target.y1:
                return target.y1 - py
            elif py > target.y2:
                return py - target.y2
            else:
                return 0
        else:
            target = self.PointClass.new(target)
            dy = py - target.y
            if dy < 0:
                dy = -dy
            return dy

    def manhattan_to(self, target: "Point[Any] | Area[Any]") -> "int | float":
        """
        Manhattan distance to target
        For Area target, calculates Manhattan distance to the closest point on the area
        """
        px, py = self.x, self.y
        if isinstance(target, Area):
            x1, y1, x2, y2 = target.x1, target.y1, target.x2, target.y2
            # Calculate closest_x
            if px < x1:
                closest_x = x1
            elif px > x2:
                closest_x = x2
            else:
                closest_x = px
            # Calculate closest_y
            if py < y1:
                closest_y = y1
            elif py > y2:
                closest_y = y2
            else:
                closest_y = py
            # Calculate distances
            dx = px - closest_x
            if dx < 0:
                dx = -dx
            dy = py - closest_y
            if dy < 0:
                dy = -dy
            return dx + dy
        else:
            target = self.PointClass.new(target)
            tx, ty = target.x, target.y
            dx = px - tx
            if dx < 0:
                dx = -dx
            dy = py - ty
            if dy < 0:
                dy = -dy
            return dx + dy

    def to_positive(self, res: "tuple[int, int]") -> Self:
        """
        Convert negative indices to positive indices based on resolution
        Similar to Python's negative indexing for arrays

        For a resolution (width, height):
        - Negative x value is converted: x -> width + x
        - Negative y value is converted: y -> height + y
        - Positive values remain unchanged

        Example:
            res = (100, 100)
            Point(-10, -20).to_positive(res) -> Point(90, 80)
            Point(-1, -1).to_positive(res) -> Point(99, 99)
            Point(50, 60).to_positive(res) -> Point(50, 60)
        """
        px, py = self.x, self.y
        if px >= 0 and py >= 0:
            return self
        rx, ry = res
        if px < 0:
            px = rx + px
        if py < 0:
            py = ry + py
        return self.PointClass(px, py)

    def __repr__(self):
        return f'{type(self).__name__}({self.x!r}, {self.y!r})'


Point.PointClass = Point


class PointFloat(Point[float], frozen=True, array_like=True, cache_hash=True):
    x: float
    y: float

    if TYPE_CHECKING:
        AreaClass: ClassVar[Type["AreaFloat"]]


class Area(Struct, Generic[T], frozen=True, array_like=True, cache_hash=True):
    if TYPE_CHECKING:
        x1: T
        y1: T
        x2: T
        y2: T
        # Class of the actual type, Area for Area and AreaFloat for AreaFloat
        AreaClass: ClassVar[Type[Self]]
        # Class of point created by area, Point for Area and PointFloat for AreaFloat
        # Type[Any] allows constructing the concrete point type without casts
        PointClass: ClassVar[Type[Any]]
    else:
        x1: int
        y1: int
        x2: int
        y2: int

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.AreaClass = cls

    @classmethod
    def zero(cls: Type[A]) -> A:
        return cls(0, 0, 0, 0)

    @classmethod
    def one(cls: Type[A]) -> A:
        return cls(1, 1, 1, 1)

    @classmethod
    def new(cls, value: "Area[Any] | tuple") -> Self:
        """
        Create an Area from a tuple, or return an existing Area

        Args:
            value (Area | tuple): Area object or (x1, y1, x2, y2) tuple

        Returns:
            Area: The existing Area or a new one
        """
        value_type = type(value)
        if value_type is cls:
            return value  # type: ignore
        if value_type is tuple:
            return cls(*value)  # type: ignore
        if isinstance(value, cls):
            return value  # type: ignore
        if isinstance(value, Area):
            return cls(value.x1, value.y1, value.x2, value.y2)
        return cls(*value)  # type: ignore

    def as_int(self, round_value=True) -> "Area":
        """
        Ensure X Y are integer
        """
        if round_value:
            return Area(int(round(self.x1)), int(round(self.y1)), int(round(self.x2)), int(round(self.y2)))
        return Area(int(self.x1), int(self.y1), int(self.x2), int(self.y2))

    @classmethod
    def from_xywh(cls, xywh: "tuple[T, T, T, T]") -> Self:
        """
        Convert a xywh area to xyxy area
        """
        x, y, w, h = xywh
        return cls(x, y, x + w, y + h)

    def to_xywh(self) -> "tuple[T, T, T, T]":
        """
        Convert xyxy area to xywh format
        """
        return self.x1, self.y1, self.x2 - self.x1, self.y2 - self.y1

    @classmethod
    def from_size(cls: Type[A], size: "tuple[T, T]") -> A:
        """
        Convert size (x, y) to Area((0, 0, x, y))
        """
        x, y = size
        return cls(0, 0, x, y)

    def with_x1(self, x: T) -> Self:
        """
        Set left boundary (x1)
        """
        return self.AreaClass(x, self.y1, self.x2, self.y2)

    def with_y1(self, y: T) -> Self:
        """
        Set top boundary (y1)
        """
        return self.AreaClass(self.x1, y, self.x2, self.y2)

    def with_x2(self, x: T) -> Self:
        """
        Set right boundary (x2)
        """
        return self.AreaClass(self.x1, self.y1, x, self.y2)

    def with_y2(self, y: T) -> Self:
        """
        Set bottom boundary (y2)
        """
        return self.AreaClass(self.x1, self.y1, self.x2, y)

    @property
    def upperleft(self) -> "Point[T]":
        return self.PointClass(self.x1, self.y1)

    @property
    def upperright(self) -> "Point[T]":
        return self.PointClass(self.x2, self.y1)

    @property
    def bottomleft(self) -> "Point[T]":
        return self.PointClass(self.x1, self.y2)

    @property
    def bottomright(self) -> "Point[T]":
        return self.PointClass(self.x2, self.y2)

    def with_upperleft(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Set upper-left corner position, maintaining size
        """
        pt: "Point[T]" = self.PointClass.new(point)
        px, py = pt.x, pt.y
        width = self.x2 - self.x1
        height = self.y2 - self.y1
        return self.AreaClass(px, py, px + width, py + height)

    def with_upperright(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Set upper-right corner position, maintaining size
        """
        pt: "Point[T]" = self.PointClass.new(point)
        px, py = pt.x, pt.y
        width = self.x2 - self.x1
        height = self.y2 - self.y1
        return self.AreaClass(px - width, py, px, py + height)

    def with_bottomleft(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Set bottom-left corner position, maintaining size
        """
        pt: "Point[T]" = self.PointClass.new(point)
        px, py = pt.x, pt.y
        width = self.x2 - self.x1
        height = self.y2 - self.y1
        return self.AreaClass(px, py - height, px + width, py)

    def with_bottomright(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Set bottom-right corner position, maintaining size
        """
        pt: "Point[T]" = self.PointClass.new(point)
        px, py = pt.x, pt.y
        width = self.x2 - self.x1
        height = self.y2 - self.y1
        return self.AreaClass(px - width, py - height, px, py)

    def with_center(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Set center position, maintaining size
        """
        pt: "Point[T]" = self.PointClass.new(point)
        return self.align_center(pt.x, pt.y)

    @property
    def valid(self) -> bool:
        """
        Area should be at least 1x1, otherwise invalid
        """
        return self.x2 > self.x1 and self.y2 > self.y1

    def is_in_screen(self, res: "tuple[int, int]") -> bool:
        """
        Check if area is within (0, 0, resolution_x, resolution_y)
        """
        rx, ry = res
        return (
            0 <= self.x1 and 0 <= self.y1 and 0 <= self.x2 and 0 <= self.y2
            and self.x1 <= rx and self.y1 <= ry and self.x2 <= rx and self.y2 <= ry
        )

    def is_in_area(self, area: "Area[Any] | tuple[T, T, T, T]") -> bool:
        """
        Check if area is within another area
        """
        area = self.AreaClass.new(area)
        return (
            area.x1 <= self.x1 and area.y1 <= self.y1 and area.x1 <= self.x2 and area.y1 <= self.y2
            and self.x1 <= area.x2 and self.y1 <= area.y2 and self.x2 <= area.x2 and self.y2 <= area.y2
        )

    def limit_in_screen(self, res: "tuple[int, int]") -> Self:
        """
        Limit area within (0, 0, resolution_x, resolution_y)
        """
        x1, y1, x2, y2 = self.x1, self.y1, self.x2, self.y2
        rx, ry = res
        if x1 < 0:
            x1 = 0
        if y1 < 0:
            y1 = 0
        if x2 < 0:
            x2 = 0
        if y2 < 0:
            y2 = 0
        if x1 > rx:
            x1 = rx
        if y1 > ry:
            y1 = ry
        if x2 > rx:
            x2 = rx
        if y2 > ry:
            y2 = ry
        return self.AreaClass.new((x1, y1, x2, y2))

    def limit_in_area(self, area: "Area[Any] | tuple[T, T, T, T]") -> Self:
        """
        Limit area within another area
        """
        area = self.AreaClass.new(area)
        x1, y1, x2, y2 = self.x1, self.y1, self.x2, self.y2
        if x1 < area.x1:
            x1 = area.x1
        if y1 < area.y1:
            y1 = area.y1
        if x2 < area.x1:
            x2 = area.x1
        if y2 < area.y1:
            y2 = area.y1
        if x1 > area.x2:
            x1 = area.x2
        if y1 > area.y2:
            y1 = area.y2
        if x2 > area.x2:
            x2 = area.x2
        if y2 > area.y2:
            y2 = area.y2
        return self.AreaClass(x1, y1, x2, y2)

    def is_intersect_area(self, area: "Area[Any] | tuple[T, T, T, T]") -> bool:
        """
        Check if this area intersects with another area
        https://www.yiiven.cn/rect-is-intersection.html
        """
        area = self.AreaClass.new(area)
        ax1, ay1, ax2, ay2 = area.x1, area.y1, area.x2, area.y2
        diff_x = ax2 + ax1 - self.x2 - self.x1
        if diff_x < 0:
            diff_x = -diff_x
        diff_y = ay2 + ay1 - self.y2 - self.y1
        if diff_y < 0:
            diff_y = -diff_y
        return diff_x <= self.x2 - self.x1 + ax2 - ax1 and diff_y <= self.y2 - self.y1 + ay2 - ay1

    def move(self, vector: "Point[Any] | tuple[T, T]") -> Self:
        """
        Moves the area by the given vector
        """
        vec: "Point[T]" = self.PointClass.new(vector)
        vx, vy = vec.x, vec.y
        return self.AreaClass(self.x1 + vx, self.y1 + vy, self.x2 + vx, self.y2 + vy)

    def move_x(self, value: T) -> Self:
        """
        Move area along X axis
        """
        return self.AreaClass(self.x1 + value, self.y1, self.x2 + value, self.y2)

    def move_y(self, value: T) -> Self:
        """
        Move area along Y axis
        """
        return self.AreaClass(self.x1, self.y1 + value, self.x2, self.y2 + value)

    def move_onto_upperleft(self, area: "Area[Any] | tuple[T, T, T, T]") -> Self:
        """
        Move area onto the upperleft of another area
        Equivalent to:
            self.move(area.upperleft)
        """
        area = self.AreaClass.new(area)
        ax1, ay1 = area.x1, area.y1
        return self.AreaClass(self.x1 + ax1, self.y1 + ay1, self.x2 + ax1, self.y2 + ay1)

    def __add__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(self.x1 + other.x1, self.y1 + other.y1, self.x2 + other.x2, self.y2 + other.y2)
        else:
            return self.AreaClass(self.x1 + other, self.y1 + other, self.x2 + other, self.y2 + other)

    def __sub__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(self.x1 - other.x1, self.y1 - other.y1, self.x2 - other.x2, self.y2 - other.y2)
        else:
            return self.AreaClass(self.x1 - other, self.y1 - other, self.x2 - other, self.y2 - other)

    def __mul__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(self.x1 * other.x1, self.y1 * other.y1, self.x2 * other.x2, self.y2 * other.y2)
        else:
            return self.AreaClass(self.x1 * other, self.y1 * other, self.x2 * other, self.y2 * other)

    def __truediv__(self, other: "Area[Any] | float") -> "AreaFloat":
        if isinstance(other, Area):
            return AreaFloat(self.x1 / other.x1, self.y1 / other.y1, self.x2 / other.x2, self.y2 / other.y2)
        else:
            return AreaFloat(self.x1 / other, self.y1 / other, self.x2 / other, self.y2 / other)

    def __floordiv__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(self.x1 // other.x1, self.y1 // other.y1, self.x2 // other.x2, self.y2 // other.y2)
        else:
            return self.AreaClass(self.x1 // other, self.y1 // other, self.x2 // other, self.y2 // other)

    def __mod__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(self.x1 % other.x1, self.y1 % other.y1, self.x2 % other.x2, self.y2 % other.y2)
        else:
            return self.AreaClass(self.x1 % other, self.y1 % other, self.x2 % other, self.y2 % other)

    def __neg__(self) -> Self:
        return self.AreaClass(-self.x1, -self.y1, -self.x2, -self.y2)

    def __abs__(self) -> Self:
        return self.AreaClass(self.x1.__abs__(), self.y1.__abs__(), self.x2.__abs__(), self.y2.__abs__())

    def __radd__(self, other: "Area[Any] | T") -> Self:
        return self.__add__(other)

    def __rsub__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(other.x1 - self.x1, other.y1 - self.y1, other.x2 - self.x2, other.y2 - self.y2)
        else:
            return self.AreaClass(other - self.x1, other - self.y1, other - self.x2, other - self.y2)

    def __rmul__(self, other: "Area[Any] | T") -> Self:
        return self.__mul__(other)

    def __rtruediv__(self, other: "Area[Any] | float") -> "AreaFloat":
        if isinstance(other, Area):
            return AreaFloat(other.x1 / self.x1, other.y1 / self.y1, other.x2 / self.x2, other.y2 / self.y2)
        else:
            return AreaFloat(other / self.x1, other / self.y1, other / self.x2, other / self.y2)

    def __rfloordiv__(self, other: "Area[Any] | T") -> Self:
        if isinstance(other, Area):
            return self.AreaClass(other.x1 // self.x1, other.y1 // self.y1, other.x2 // self.x2, other.y2 // self.y2)
        else:
            return self.AreaClass(other // self.x1, other // self.y1, other // self.x2, other // self.y2)

    def inset(self, value: T) -> Self:
        """
        Shrinks the area by padding amount on all sides
        Note that you may get an invalid area after inset
        """
        return self.AreaClass(self.x1 + value, self.y1 + value, self.x2 - value, self.y2 - value)

    def outset(self, value: T) -> Self:
        """
        Expands the area by padding amount on all sides
        """
        return self.AreaClass(self.x1 - value, self.y1 - value, self.x2 + value, self.y2 + value)

    def inset_x(self, value: T) -> Self:
        """
        Shrink the area horizontally by padding amount
        Note that you may get an invalid area after inset
        """
        return self.AreaClass(self.x1 + value, self.y1, self.x2 - value, self.y2)

    def inset_y(self, value: T) -> Self:
        """
        Shrink the area vertically by padding amount
        Note that you may get an invalid area after inset
        """
        return self.AreaClass(self.x1, self.y1 + value, self.x2, self.y2 - value)

    def outset_x(self, value: T) -> Self:
        """
        Expand the area horizontally by padding amount
        """
        return self.AreaClass(self.x1 - value, self.y1, self.x2 + value, self.y2)

    def outset_y(self, value: T) -> Self:
        """
        Expand the area vertically by padding amount
        """
        return self.AreaClass(self.x1, self.y1 - value, self.x2, self.y2 + value)

    def inset_xy(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Shrinks the area by padding X Y
        Note that you may get an invalid area after inset
        """
        pt: "Point[T]" = self.PointClass.new(point)
        px, py = pt.x, pt.y
        return self.AreaClass(self.x1 + px, self.y1 + py, self.x2 - px, self.y2 - py)

    def outset_xy(self, point: "Point[Any] | tuple[T, T]") -> Self:
        """
        Expands the area by padding X Y
        """
        pt: "Point[T]" = self.PointClass.new(point)
        px, py = pt.x, pt.y
        return self.AreaClass(self.x1 - px, self.y1 - py, self.x2 + px, self.y2 + py)

    def size(self) -> "Point[T]":
        return self.PointClass(self.x2 - self.x1, self.y2 - self.y1)

    def center(self) -> "Point[T]":
        return self.PointClass((self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2)

    def distance_to(self, target: "Point[Any] | Area[Any]") -> float:
        """
        Euclidean distance to target
        For Point target, calculates distance to the closest point on this area
        For Area target, calculates distance between closest points (0 if intersecting)
        """
        if isinstance(target, Point):
            tx, ty = target.x, target.y
            # Calculate closest point on area
            if tx < self.x1:
                closest_x = self.x1
            elif tx > self.x2:
                closest_x = self.x2
            else:
                closest_x = tx
            if ty < self.y1:
                closest_y = self.y1
            elif ty > self.y2:
                closest_y = self.y2
            else:
                closest_y = ty
            dx = tx - closest_x
            dy = ty - closest_y
            return (dx * dx + dy * dy) ** 0.5
        else:
            # target is Area - using similar algorithm to is_intersect_area
            target = self.AreaClass.new(target)
            ax1, ay1, ax2, ay2 = target.x1, target.y1, target.x2, target.y2

            # Calculate center distance difference
            diff_x = ax2 + ax1 - self.x2 - self.x1
            if diff_x < 0:
                diff_x = -diff_x
            diff_y = ay2 + ay1 - self.y2 - self.y1
            if diff_y < 0:
                diff_y = -diff_y

            # Calculate size sums
            sum_width = self.x2 - self.x1 + ax2 - ax1
            sum_height = self.y2 - self.y1 + ay2 - ay1

            # Check if intersecting
            if diff_x <= sum_width and diff_y <= sum_height:
                return 0.0

            # Calculate edge distances
            # X direction distance
            if ax2 < self.x1:
                dx = self.x1 - ax2
            elif ax1 > self.x2:
                dx = ax1 - self.x2
            else:
                dx = 0

            # Y direction distance
            if ay2 < self.y1:
                dy = self.y1 - ay2
            elif ay1 > self.y2:
                dy = ay1 - self.y2
            else:
                dy = 0

            return (dx * dx + dy * dy) ** 0.5

    def distance_x_to(self, target: "Point[Any] | Area[Any]") -> "int | float":
        """
        X-axis distance to target
        For Point target, calculates X distance to the closest edge
        For Area target, calculates X distance between closest edges (0 if overlapping on X)
        """
        if isinstance(target, Point):
            tx = target.x
            if tx < self.x1:
                return self.x1 - tx
            elif tx > self.x2:
                return tx - self.x2
            else:
                return 0
        else:
            # target is Area
            target = self.AreaClass.new(target)
            if target.x2 < self.x1:
                return self.x1 - target.x2
            elif target.x1 > self.x2:
                return target.x1 - self.x2
            else:
                return 0

    def distance_y_to(self, target: "Point[Any] | Area[Any]") -> "int | float":
        """
        Y-axis distance to target
        For Point target, calculates Y distance to the closest edge
        For Area target, calculates Y distance between closest edges (0 if overlapping on Y)
        """
        if isinstance(target, Point):
            ty = target.y
            if ty < self.y1:
                return self.y1 - ty
            elif ty > self.y2:
                return ty - self.y2
            else:
                return 0
        else:
            # target is Area
            target = self.AreaClass.new(target)
            if target.y2 < self.y1:
                return self.y1 - target.y2
            elif target.y1 > self.y2:
                return target.y1 - self.y2
            else:
                return 0

    def manhattan_to(self, target: "Point[Any] | Area[Any]") -> "int | float":
        """
        Manhattan distance to target
        For Point target, calculates Manhattan distance to the closest point on this area
        For Area target, calculates Manhattan distance between closest points (0 if intersecting)
        """
        if isinstance(target, Point):
            tx, ty = target.x, target.y
            # Calculate closest point on area
            if tx < self.x1:
                closest_x = self.x1
            elif tx > self.x2:
                closest_x = self.x2
            else:
                closest_x = tx
            if ty < self.y1:
                closest_y = self.y1
            elif ty > self.y2:
                closest_y = self.y2
            else:
                closest_y = ty
            # Calculate distances
            dx = tx - closest_x
            if dx < 0:
                dx = -dx
            dy = ty - closest_y
            if dy < 0:
                dy = -dy
            return dx + dy
        else:
            # target is Area - using similar algorithm to is_intersect_area
            target = self.AreaClass.new(target)
            ax1, ay1, ax2, ay2 = target.x1, target.y1, target.x2, target.y2

            # Calculate center distance difference
            diff_x = ax2 + ax1 - self.x2 - self.x1
            if diff_x < 0:
                diff_x = -diff_x
            diff_y = ay2 + ay1 - self.y2 - self.y1
            if diff_y < 0:
                diff_y = -diff_y

            # Calculate size sums
            sum_width = self.x2 - self.x1 + ax2 - ax1
            sum_height = self.y2 - self.y1 + ay2 - ay1

            # Check if intersecting
            if diff_x <= sum_width and diff_y <= sum_height:
                return 0

            # Calculate edge distances
            # X direction distance
            if ax2 < self.x1:
                dx = self.x1 - ax2
            elif ax1 > self.x2:
                dx = ax1 - self.x2
            else:
                dx = 0

            # Y direction distance
            if ay2 < self.y1:
                dy = self.y1 - ay2
            elif ay1 > self.y2:
                dy = ay1 - self.y2
            else:
                dy = 0

            return dx + dy

    def align_left(self, x: T) -> Self:
        """
        Align the left edge (x1) to the specified x coordinate, maintaining size
        """
        width = self.x2 - self.x1
        return self.AreaClass(x, self.y1, x + width, self.y2)

    def align_right(self, x: T) -> Self:
        """
        Align the right edge (x2) to the specified x coordinate, maintaining size
        """
        width = self.x2 - self.x1
        return self.AreaClass(x - width, self.y1, x, self.y2)

    def align_top(self, y: T) -> Self:
        """
        Align the top edge (y1) to the specified y coordinate, maintaining size
        """
        height = self.y2 - self.y1
        return self.AreaClass(self.x1, y, self.x2, y + height)

    def align_bottom(self, y: T) -> Self:
        """
        Align the bottom edge (y2) to the specified y coordinate, maintaining size
        """
        height = self.y2 - self.y1
        return self.AreaClass(self.x1, y - height, self.x2, y)

    def align_center_x(self, x: T) -> Self:
        """
        Align the horizontal center to the specified x coordinate, maintaining size
        """
        return self.move_x(x - self.center().x)

    def align_center_y(self, y: T) -> Self:
        """
        Align the vertical center to the specified y coordinate, maintaining size
        """
        return self.move_y(y - self.center().y)

    def align_center(self, x: T, y: T) -> Self:
        """
        Align the center to the specified (x, y) coordinate, maintaining size
        Equivalent to with_center(Point((x, y)))
        """
        half_width = (self.x2 - self.x1) // 2
        half_height = (self.y2 - self.y1) // 2
        return self.AreaClass(x - half_width, y - half_height, x + half_width, y + half_height)

    def to_positive(self, res: "tuple[int, int]") -> Self:
        """
        Convert negative indices to positive indices based on resolution
        Similar to Python's negative indexing for arrays

        For a resolution (width, height):
        - Negative x values are converted: x -> width + x
        - Negative y values are converted: y -> height + y
        - Positive values remain unchanged

        Example:
            res = (100, 100)
            Area(-10, -20, 50, 60).to_positive(res) -> Area(90, 80, 50, 60)
            Area(-1, -1, -1, -1).to_positive(res) -> Area(99, 99, 99, 99)
        """
        x1, y1, x2, y2 = self.x1, self.y1, self.x2, self.y2
        if x1 >= 0 and y1 >= 0 and x2 >= 0 and y2 >= 0:
            return self
        rx, ry = res
        if x1 < 0:
            x1 = rx + x1
        if x2 < 0:
            x2 = rx + x2
        if y1 < 0:
            y1 = ry + y1
        if y2 < 0:
            y2 = ry + y2
        return self.AreaClass(x1, y1, x2, y2)

    def __repr__(self):
        return f'{type(self).__name__}({self.x1!r}, {self.y1!r}, {self.x2!r}, {self.y2!r})'


Area.AreaClass = Area
Area.PointClass = Point
Point.AreaClass = Area


class AreaFloat(Area[float], frozen=True, array_like=True, cache_hash=True):
    x1: float
    y1: float
    x2: float
    y2: float

    if TYPE_CHECKING:
        # Class of point created by area, Point for Area and PointFloat for AreaFloat
        PointClass: ClassVar[Type[PointFloat]]

    def center(self) -> "PointFloat":
        return self.PointClass((self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2)

    def align_center(self, x: float, y: float) -> Self:
        half_width = (self.x2 - self.x1) / 2
        half_height = (self.y2 - self.y1) / 2
        return self.AreaClass(x - half_width, y - half_height, x + half_width, y + half_height)


AreaFloat.PointClass = PointFloat
PointFloat.AreaClass = AreaFloat
