import math

import msgspec
import pytest
from typing_extensions import get_args, get_origin

from alasio.base.op import Area, AreaFloat, Point, PointFloat

pytestmark = [
    pytest.mark.parallel,
]


class TestPointStruct:
    """Point is an immutable msgspec Struct, it does not behave like a tuple"""

    def test_is_msgspec_struct(self):
        assert issubclass(Point, msgspec.Struct)
        assert Point.__struct_fields__ == ('x', 'y')
        assert Point.__annotations__['x'] is int
        assert Point.__annotations__['y'] is int
        assert not issubclass(Point, tuple)
        assert Point.__struct_config__.frozen is True
        assert Point.__struct_config__.array_like is True
        assert Point.__struct_config__.cache_hash is True

    def test_point_class(self):
        assert Point.PointClass is Point
        assert PointFloat.PointClass is PointFloat
        assert Point.AreaClass is Area
        assert PointFloat.AreaClass is AreaFloat
        assert Point(1, 2).with_x(3) == Point(3, 2)
        assert type(Point(1, 2).with_x(3)) is Point
        assert type(PointFloat(1.5, 2.5).with_x(3.5)) is PointFloat
        assert type(PointFloat(1.5, 2.5) + PointFloat(0.5, 0.5)) is PointFloat

    def test_subclass_updates_point_class(self):
        class PointChild(Point):
            pass

        assert PointChild.PointClass is PointChild

    def test_construct_positional_and_keyword(self):
        assert Point(1, 2).x == 1
        assert Point(1, 2).y == 2
        assert Point(x=1, y=2) == Point(1, 2)
        assert Point(y=2, x=1) == Point(1, 2)

    def test_construct_requires_both_fields(self):
        with pytest.raises(TypeError):
            Point(1)

    def test_frozen(self):
        point = Point(1, 2)
        with pytest.raises(AttributeError):
            point.x = 3
        assert point == Point(1, 2)

    def test_json_array_like_round_trip(self):
        point = Point(1, 2)
        encoded = msgspec.json.encode(point)
        assert encoded == b'[1,2]'
        decoded = msgspec.json.decode(encoded, type=Point)
        assert isinstance(decoded, Point)
        assert decoded == point
        assert decoded.x == 1
        assert decoded.y == 2

    def test_json_rejects_float_values(self):
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(b'[1.5,2.5]', type=Point)

    def test_msgpack_array_like_round_trip(self):
        point = Point(1, 2)
        encoded = msgspec.msgpack.encode(point)
        assert encoded == b'\x92\x01\x02'
        assert msgspec.msgpack.decode(encoded, type=Point) == point

    def test_json_rejects_object_encoding(self):
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(b'{"x": 1, "y": 2}', type=Point)

    def test_not_tuple_compatible(self):
        point = Point(1, 2)
        assert not hasattr(Point, '__iter__')
        assert not hasattr(Point, '__len__')
        assert not hasattr(Point, '__getitem__')
        with pytest.raises(TypeError):
            len(point)
        with pytest.raises(TypeError):
            tuple(point)
        with pytest.raises(TypeError):
            _ = point[0]
        with pytest.raises(TypeError):
            x, y = point

    def test_repr(self):
        assert repr(Point(1, 2)) == 'Point(1, 2)'
        assert str(Point(1, 2)) == 'Point(1, 2)'

    def test_equality(self):
        point = Point(1, 2)
        assert point == Point(1, 2)
        assert point != Point(2, 1)
        assert point != (1, 2)
        assert (1, 2) != point
        assert point != [1, 2]
        assert point != object()

    def test_hashable(self):
        point = Point(1, 2)
        assert Point.__hash__ is not None
        assert hash(point) == hash(Point(1, 2))
        assert {point: 'value'}[Point(1, 2)] == 'value'
        assert {point} == {Point(1, 2)}

    def test_equality_with_numeric_values(self):
        assert Point(1, 2) == Point(1, 2)
        assert Point(1, 2) != PointFloat(1.0, 2.0)


class TestPointFactory:
    def test_zero_and_one(self):
        assert Point.zero() == Point(0, 0)
        assert Point.one() == Point(1, 1)
        assert isinstance(Point.zero(), Point)
        assert isinstance(Point.one(), Point)

    def test_new_from_tuple(self):
        point = Point.new((1, 2))
        assert point == Point(1, 2)
        assert isinstance(point, Point)

    def test_new_from_point_returns_same_object(self):
        point = Point(1, 2)
        assert Point.new(point) is point

    def test_new_accepts_point_and_tuple_subclasses(self):
        class PointChild(Point):
            pass

        class TupleChild(tuple):
            pass

        point = PointChild(1, 2)
        assert Point.new(point) is point
        assert Point.new(TupleChild((1, 2))) == Point(1, 2)

    @pytest.mark.parametrize("value", [(1,), (1, 2, 3), ()])
    def test_new_invalid_tuple(self, value):
        with pytest.raises(TypeError):
            Point.new(value)

    @pytest.mark.parametrize(
        "point, round_value, expected",
        [
            (PointFloat(1.4, 2.6), True, Point(1, 3)),
            (PointFloat(1.4, 2.6), False, Point(1, 2)),
            (PointFloat(-1.4, -2.6), True, Point(-1, -3)),
            (PointFloat(-1.4, -2.6), False, Point(-1, -2)),
            (Point(1, 2), True, Point(1, 2)),
            (Point(1, 2), False, Point(1, 2)),
        ],
    )
    def test_as_int(self, point, round_value, expected):
        result = point.as_int(round_value=round_value)
        assert result == expected
        assert isinstance(result, Point)
        assert isinstance(result.x, int)
        assert isinstance(result.y, int)


class TestPointTransform:
    def test_with_x_and_with_y(self):
        point = Point(1, 2)
        assert point.with_x(10) == Point(10, 2)
        assert point.with_y(20) == Point(1, 20)
        assert point == Point(1, 2)

    @pytest.mark.parametrize(
        "method, args, expected",
        [
            ('move', (Point(3, 4),), Point(4, 6)),
            ('move', (Point(-3, -4),), Point(-2, -2)),
            ('move_x', (5,), Point(6, 2)),
            ('move_x', (-5,), Point(-4, 2)),
            ('move_y', (5,), Point(1, 7)),
            ('move_y', (-5,), Point(1, -3)),
        ],
    )
    def test_move(self, method, args, expected):
        point = Point(1, 2)
        result = getattr(point, method)(*args)
        assert result == expected
        assert isinstance(result, Point)
        assert point == Point(1, 2)


class TestPointArithmetic:
    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(1, 2), Point(3, 4), Point(4, 6)),
            (Point(1, 2), 3, Point(4, 5)),
        ],
    )
    def test_add(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(5, 7), Point(2, 3), Point(3, 4)),
            (Point(5, 7), 2, Point(3, 5)),
        ],
    )
    def test_sub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(3, 4), Point(2, 5), Point(6, 20)),
            (Point(3, 4), 2, Point(6, 8)),
        ],
    )
    def test_mul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(6, 8), Point(2, 4), PointFloat(3.0, 2.0)),
            (Point(7, 9), 2, PointFloat(3.5, 4.5)),
        ],
    )
    def test_truediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(7, 9), Point(2, 4), Point(3, 2)),
            (Point(7, 9), 2, Point(3, 4)),
        ],
    )
    def test_floordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(7, 9), Point(4, 5), Point(3, 4)),
            (Point(7, 9), 4, Point(3, 1)),
        ],
    )
    def test_mod(self, left, right, expected):
        result = left % right
        assert result == expected
        assert isinstance(result, Point)

    def test_neg_and_abs(self):
        assert -Point(3, -4) == Point(-3, 4)
        assert abs(Point(-3, 4)) == Point(3, 4)
        assert abs(Point(3, -4)) == Point(3, 4)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (5, Point(1, 2), Point(6, 7)),
            (Point(5, 6), Point(2, 3), Point(7, 9)),
        ],
    )
    def test_radd(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (5, Point(1, 2), Point(4, 3)),
            (Point(5, 6), Point(2, 3), Point(3, 3)),
        ],
    )
    def test_rsub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (3, Point(1, 2), Point(3, 6)),
            (Point(3, 4), Point(1, 2), Point(3, 8)),
        ],
    )
    def test_rmul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (10, Point(2, 5), PointFloat(5.0, 2.0)),
            (Point(10, 20), Point(2, 4), PointFloat(5.0, 5.0)),
        ],
    )
    def test_rtruediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (10, Point(3, 4), Point(3, 2)),
            (Point(10, 21), Point(3, 4), Point(3, 5)),
        ],
    )
    def test_rfloordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, Point)

    def test_direct_reverse_point_branches(self):
        # These branches are not reachable through operators when both operands are
        # Point (the left operand's normal method wins), but they are public methods.
        assert Point(5, 6).__rsub__(Point(2, 3)) == Point(-3, -3)
        assert Point(2, 4).__rtruediv__(Point(10, 20)) == PointFloat(5.0, 5.0)
        assert Point(3, 4).__rfloordiv__(Point(10, 21)) == Point(3, 5)


class TestPointVector:
    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(3, 4), 5.0),
            (Point(0, 0), 0.0),
            (Point(-3, -4), 5.0),
            (Point(1, 1), math.sqrt(2)),
        ],
    )
    def test_magnitude(self, point, expected):
        assert point.magnitude() == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(3, 4), PointFloat(0.6, 0.8)),
            (Point(-3, -4), PointFloat(-0.6, -0.8)),
            (Point(5, 0), PointFloat(1.0, 0.0)),
            (Point(0, -5), PointFloat(0.0, -1.0)),
        ],
    )
    def test_normalize(self, point, expected):
        result = point.normalize()
        assert isinstance(result, PointFloat)
        assert result.x == pytest.approx(expected.x)
        assert result.y == pytest.approx(expected.y)
        assert result.magnitude() == pytest.approx(1.0)

    def test_normalize_zero(self):
        result = Point(0, 0).normalize()
        assert result == PointFloat(0.0, 0.0)
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(1, 2), Point(3, 4), 11),
            (Point(1, 0), Point(0, 1), 0),
            (Point(-1, 2), Point(3, -4), -11),
        ],
    )
    def test_dot(self, left, right, expected):
        assert left.dot(right) == expected

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Point(1, 2), Point(3, 4), -2),
            (Point(1, 0), Point(0, 1), 1),
            (Point(2, 4), Point(1, 2), 0),
            (Point(0, 1), Point(1, 0), -1),
        ],
    )
    def test_cross(self, left, right, expected):
        assert left.cross(right) == expected


class TestPointBounds:
    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(0, 0), True),
            (Point(50, 100), True),
            (Point(100, 200), True),
            (Point(100, 0), True),
            (Point(0, 200), True),
            (Point(-1, 0), False),
            (Point(0, -1), False),
            (Point(101, 200), False),
            (Point(100, 201), False),
        ],
    )
    def test_is_in_screen(self, point, expected):
        assert point.is_in_screen((100, 200)) is expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(10, 20), True),
            (Point(30, 40), True),
            (Point(20, 30), True),
            (Point(9, 30), False),
            (Point(31, 30), False),
            (Point(20, 19), False),
            (Point(20, 41), False),
        ],
    )
    def test_is_in_area(self, point, expected):
        area = Area(10, 20, 30, 40)
        assert point.is_in_area(area) is expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(50, 100), Point(50, 100)),
            (Point(-5, 100), Point(0, 100)),
            (Point(150, 100), Point(100, 100)),
            (Point(50, -5), Point(50, 0)),
            (Point(50, 250), Point(50, 200)),
            (Point(-5, -5), Point(0, 0)),
            (Point(150, 250), Point(100, 200)),
            (Point(0, 200), Point(0, 200)),
            (Point(100, 0), Point(100, 0)),
        ],
    )
    def test_limit_in_screen(self, point, expected):
        result = point.limit_in_screen((100, 200))
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(20, 30), Point(20, 30)),
            (Point(10, 20), Point(10, 20)),
            (Point(30, 40), Point(30, 40)),
            (Point(5, 30), Point(10, 30)),
            (Point(35, 30), Point(30, 30)),
            (Point(20, 15), Point(20, 20)),
            (Point(20, 45), Point(20, 40)),
            (Point(0, 100), Point(10, 40)),
            (Point(100, 0), Point(30, 20)),
        ],
    )
    def test_limit_in_area(self, point, expected):
        result = point.limit_in_area(Area(10, 20, 30, 40))
        assert result == expected
        assert isinstance(result, Point)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(-10, -20), Point(90, 80)),
            (Point(-1, -1), Point(99, 99)),
            (Point(50, 60), Point(50, 60)),
            (Point(0, 0), Point(0, 0)),
            (Point(-10, 20), Point(90, 20)),
            (Point(20, -10), Point(20, 90)),
            (Point(-1, 50), Point(99, 50)),
            (Point(50, -1), Point(50, 99)),
        ],
    )
    def test_to_positive(self, point, expected):
        result = point.to_positive((100, 100))
        assert result == expected
        assert isinstance(result, Point)

    def test_to_positive_returns_self_when_already_positive(self):
        point = Point(50, 60)
        assert point.to_positive((100, 100)) is point


class TestPointDistance:
    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (Point(0, 0), Point(3, 4), 5.0),
            (Point(3, 4), Point(0, 0), 5.0),
            (Point(1, 1), Point(1, 1), 0.0),
            (Point(-1, -1), Point(2, 3), 5.0),
        ],
    )
    def test_distance_to_point(self, point, target, expected):
        assert point.distance_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(15, 15), 0.0),
            (Point(10, 10), 0.0),
            (Point(20, 20), 0.0),
            (Point(5, 15), 5.0),
            (Point(25, 15), 5.0),
            (Point(15, 5), 5.0),
            (Point(15, 25), 5.0),
            (Point(5, 5), math.sqrt(50)),
            (Point(25, 25), math.sqrt(50)),
            (Point(5, 25), math.sqrt(50)),
            (Point(25, 5), math.sqrt(50)),
        ],
    )
    def test_distance_to_area(self, point, expected):
        area = Area(10, 10, 20, 20)
        assert point.distance_to(area) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (Point(1, 10), Point(4, 20), 3),
            (Point(4, 10), Point(1, 20), 3),
            (Point(2, 10), Point(2, 20), 0),
            (Point(-2, 10), Point(2, 20), 4),
        ],
    )
    def test_distance_x_to_point(self, point, target, expected):
        assert point.distance_x_to(target) == expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(5, 100), 5),
            (Point(25, 0), 5),
            (Point(15, 100), 0),
            (Point(10, 100), 0),
            (Point(20, 100), 0),
        ],
    )
    def test_distance_x_to_area(self, point, expected):
        assert point.distance_x_to(Area(10, 10, 20, 20)) == expected

    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (Point(10, 1), Point(20, 4), 3),
            (Point(10, 4), Point(20, 1), 3),
            (Point(10, 2), Point(20, 2), 0),
            (Point(10, -2), Point(20, 2), 4),
        ],
    )
    def test_distance_y_to_point(self, point, target, expected):
        assert point.distance_y_to(target) == expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(100, 5), 5),
            (Point(0, 25), 5),
            (Point(100, 15), 0),
            (Point(100, 10), 0),
            (Point(100, 20), 0),
        ],
    )
    def test_distance_y_to_area(self, point, expected):
        assert point.distance_y_to(Area(10, 10, 20, 20)) == expected

    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (Point(0, 0), Point(3, 4), 7),
            (Point(-1, -2), Point(2, 2), 7),
            (Point(2, 2), Point(2, 2), 0),
        ],
    )
    def test_manhattan_to_point(self, point, target, expected):
        assert point.manhattan_to(target) == expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(15, 15), 0),
            (Point(10, 10), 0),
            (Point(5, 15), 5),
            (Point(25, 15), 5),
            (Point(15, 5), 5),
            (Point(15, 25), 5),
            (Point(5, 5), 10),
            (Point(25, 25), 10),
            (Point(5, 25), 10),
            (Point(25, 5), 10),
        ],
    )
    def test_manhattan_to_area(self, point, expected):
        assert point.manhattan_to(Area(10, 10, 20, 20)) == expected


class TestAreaStruct:
    """Area is an immutable msgspec Struct, it does not behave like a tuple"""

    def test_is_msgspec_struct(self):
        assert issubclass(Area, msgspec.Struct)
        assert Area.__struct_fields__ == ('x1', 'y1', 'x2', 'y2')
        assert Area.__annotations__['x1'] is int
        assert Area.__annotations__['y1'] is int
        assert Area.__annotations__['x2'] is int
        assert Area.__annotations__['y2'] is int
        assert not issubclass(Area, tuple)
        assert Area.__struct_config__.frozen is True
        assert Area.__struct_config__.array_like is True
        assert Area.__struct_config__.cache_hash is True

    def test_area_class(self):
        assert Area.AreaClass is Area
        assert AreaFloat.AreaClass is AreaFloat
        assert Area.PointClass is Point
        assert AreaFloat.PointClass is PointFloat
        assert type(Area(1, 2, 3, 4).with_x1(5)) is Area
        assert type(AreaFloat(1.5, 2.5, 3.5, 4.5).with_x1(5.5)) is AreaFloat

    def test_subclass_updates_area_class(self):
        class AreaChild(Area):
            pass

        assert AreaChild.AreaClass is AreaChild

    def test_construct_positional_and_keyword(self):
        area = Area(1, 2, 3, 4)
        assert (area.x1, area.y1, area.x2, area.y2) == (1, 2, 3, 4)
        assert area == Area(x1=1, y1=2, x2=3, y2=4)
        assert area == Area(y2=4, x2=3, y1=2, x1=1)

    def test_construct_requires_all_fields(self):
        with pytest.raises(TypeError):
            Area(1, 2, 3)

    def test_frozen(self):
        area = Area(1, 2, 3, 4)
        with pytest.raises(AttributeError):
            area.x1 = 5
        assert area == Area(1, 2, 3, 4)

    def test_json_array_like_round_trip(self):
        area = Area(10, 20, 30, 40)
        encoded = msgspec.json.encode(area)
        assert encoded == b'[10,20,30,40]'
        decoded = msgspec.json.decode(encoded, type=Area)
        assert isinstance(decoded, Area)
        assert decoded == area
        assert (decoded.x1, decoded.y1, decoded.x2, decoded.y2) == (10, 20, 30, 40)

    def test_json_rejects_float_values(self):
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(b'[1.5,2.5,3.5,4.5]', type=Area)

    def test_msgpack_array_like_round_trip(self):
        area = Area(10, 20, 30, 40)
        encoded = msgspec.msgpack.encode(area)
        assert encoded == b'\x94\x0a\x14\x1e\x28'
        assert msgspec.msgpack.decode(encoded, type=Area) == area

    def test_json_rejects_object_encoding(self):
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(b'{"x1": 1, "y1": 2, "x2": 3, "y2": 4}', type=Area)

    def test_not_tuple_compatible(self):
        area = Area(10, 20, 30, 40)
        assert not hasattr(Area, '__iter__')
        assert not hasattr(Area, '__len__')
        assert not hasattr(Area, '__getitem__')
        with pytest.raises(TypeError):
            len(area)
        with pytest.raises(TypeError):
            tuple(area)
        with pytest.raises(TypeError):
            _ = area[0]
        with pytest.raises(TypeError):
            x1, y1, x2, y2 = area

    def test_repr(self):
        assert repr(Area(10, 20, 30, 40)) == 'Area(10, 20, 30, 40)'
        assert str(Area(10, 20, 30, 40)) == 'Area(10, 20, 30, 40)'

    def test_equality(self):
        area = Area(10, 20, 30, 40)
        assert area == Area(10, 20, 30, 40)
        assert area != Area(10, 20, 30, 41)
        assert area != (10, 20, 30, 40)
        assert (10, 20, 30, 40) != area
        assert area != [10, 20, 30, 40]
        assert area != Point(10, 20)
        assert area != object()

    def test_hashable(self):
        area = Area(10, 20, 30, 40)
        assert Area.__hash__ is not None
        assert hash(area) == hash(Area(10, 20, 30, 40))
        assert {area: 'value'}[Area(10, 20, 30, 40)] == 'value'
        assert {area} == {Area(10, 20, 30, 40)}

    def test_equality_with_numeric_values(self):
        assert Area(10, 20, 30, 40) == Area(10, 20, 30, 40)
        assert Area(10, 20, 30, 40) != AreaFloat(10.0, 20.0, 30.0, 40.0)


class TestAreaFactoryAndConversion:
    def test_zero_and_one(self):
        assert Area.zero() == Area(0, 0, 0, 0)
        assert Area.one() == Area(1, 1, 1, 1)
        assert isinstance(Area.zero(), Area)
        assert isinstance(Area.one(), Area)

    def test_new_from_tuple(self):
        area = Area.new((1, 2, 3, 4))
        assert area == Area(1, 2, 3, 4)
        assert isinstance(area, Area)

    def test_new_from_area_returns_same_object(self):
        area = Area(1, 2, 3, 4)
        assert Area.new(area) is area

    def test_new_accepts_area_and_tuple_subclasses(self):
        class AreaChild(Area):
            pass

        class TupleChild(tuple):
            pass

        area = AreaChild(1, 2, 3, 4)
        assert Area.new(area) is area
        assert Area.new(TupleChild((1, 2, 3, 4))) == Area(1, 2, 3, 4)

    @pytest.mark.parametrize("value", [(1, 2, 3), (1, 2, 3, 4, 5), ()])
    def test_new_invalid_tuple(self, value):
        with pytest.raises(TypeError):
            Area.new(value)

    @pytest.mark.parametrize(
        "area, round_value, expected",
        [
            (AreaFloat(1.4, 2.6, 3.2, 4.9), True, Area(1, 3, 3, 5)),
            (AreaFloat(1.4, 2.6, 3.2, 4.9), False, Area(1, 2, 3, 4)),
            (AreaFloat(-1.4, -2.6, -3.2, -4.9), True, Area(-1, -3, -3, -5)),
            (AreaFloat(-1.4, -2.6, -3.2, -4.9), False, Area(-1, -2, -3, -4)),
            (Area(10, 20, 30, 40), True, Area(10, 20, 30, 40)),
            (Area(10, 20, 30, 40), False, Area(10, 20, 30, 40)),
        ],
    )
    def test_as_int(self, area, round_value, expected):
        result = area.as_int(round_value=round_value)
        assert result == expected
        assert isinstance(result, Area)
        assert all(isinstance(value, int) for value in (result.x1, result.y1, result.x2, result.y2))

    @pytest.mark.parametrize(
        "xywh, expected",
        [
            ((1, 2, 10, 20), Area(1, 2, 11, 22)),
            ((0, 0, 0, 0), Area(0, 0, 0, 0)),
            ((-5, -6, 10, 20), Area(-5, -6, 5, 14)),
        ],
    )
    def test_from_xywh(self, xywh, expected):
        result = Area.from_xywh(xywh)
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(1, 2, 11, 22), (1, 2, 10, 20)),
            (Area(0, 0, 0, 0), (0, 0, 0, 0)),
            (Area(-5, -6, 5, 14), (-5, -6, 10, 20)),
        ],
    )
    def test_to_xywh(self, area, expected):
        assert area.to_xywh() == expected

    def test_xywh_round_trip(self):
        area = Area(10, 20, 30, 50)
        assert Area.from_xywh(area.to_xywh()) == area

    @pytest.mark.parametrize(
        "size, expected",
        [
            ((100, 200), Area(0, 0, 100, 200)),
            ((0, 0), Area(0, 0, 0, 0)),
            ((-10, -20), Area(0, 0, -10, -20)),
        ],
    )
    def test_from_size(self, size, expected):
        result = Area.from_size(size)
        assert result == expected
        assert isinstance(result, Area)


class TestAreaFields:
    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('with_x1', 5, Area(5, 20, 30, 40)),
            ('with_y1', 5, Area(10, 5, 30, 40)),
            ('with_x2', 50, Area(10, 20, 50, 40)),
            ('with_y2', 60, Area(10, 20, 30, 60)),
        ],
    )
    def test_with_boundary(self, method, value, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, Area)
        assert area == Area(10, 20, 30, 40)

    def test_corner_points(self):
        area = Area(10, 20, 30, 40)
        assert area.upperleft == Point(10, 20)
        assert area.upperright == Point(30, 20)
        assert area.bottomleft == Point(10, 40)
        assert area.bottomright == Point(30, 40)
        for corner in (
            area.upperleft, area.upperright, area.bottomleft, area.bottomright,
        ):
            assert isinstance(corner, Point)

    @pytest.mark.parametrize(
        "method, point, expected",
        [
            ('with_upperleft', Point(5, 6), Area(5, 6, 25, 26)),
            ('with_upperright', Point(50, 6), Area(30, 6, 50, 26)),
            ('with_bottomleft', Point(5, 60), Area(5, 40, 25, 60)),
            ('with_bottomright', Point(50, 60), Area(30, 40, 50, 60)),
        ],
    )
    def test_with_corner(self, method, point, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(point)
        assert result == expected
        assert isinstance(result, Area)
        assert result.size() == area.size()

    @pytest.mark.parametrize(
        "area, point, expected",
        [
            (Area(10, 20, 30, 40), Point(100, 200), Area(90, 190, 110, 210)),
            (Area(10, 20, 31, 41), Point(100, 200), Area(90, 190, 110, 210)),
            (Area(0, 0, 1, 1), Point(0, 0), Area(0, 0, 0, 0)),
            (Area(10, 20, 14, 26), Point(100, 200), Area(98, 197, 102, 203)),
        ],
    )
    def test_with_center(self, area, point, expected):
        result = area.with_center(point)
        assert result == expected
        assert isinstance(result, Area)

    def test_with_center_maintains_size_of_even_area(self):
        area = Area(10, 20, 30, 40)
        assert area.with_center(Point(100, 200)).size() == area.size()

    @pytest.mark.parametrize(
        "area, expected_size, expected_center",
        [
            (Area(10, 20, 30, 40), Point(20, 20), Point(20, 30)),
            (Area(10, 20, 31, 41), Point(21, 21), Point(20, 30)),
            (Area(0, 0, 0, 0), Point(0, 0), Point(0, 0)),
            (Area(5, 5, 15, 15), Point(10, 10), Point(10, 10)),
            (Area(10, 20, 11, 21), Point(1, 1), Point(10, 20)),
        ],
    )
    def test_size_and_center(self, area, expected_size, expected_center):
        assert area.size() == expected_size
        assert area.center() == expected_center
        assert isinstance(area.size(), Point)
        assert isinstance(area.center(), Point)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(0, 0, 1, 1), True),
            (Area(10, 20, 30, 40), True),
            (Area(10, 20, 11, 21), True),
            (Area(0, 0, 0, 1), False),
            (Area(0, 0, 1, 0), False),
            (Area(0, 0, 0, 0), False),
            (Area(10, 10, 5, 20), False),
            (Area(10, 10, 20, 5), False),
            (Area(20, 20, 10, 10), False),
        ],
    )
    def test_valid(self, area, expected):
        assert area.valid is expected


class TestAreaBounds:
    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(0, 0, 100, 200), True),
            (Area(10, 20, 30, 40), True),
            (Area(1, 1, 100, 200), True),
            (Area(-1, 0, 10, 10), False),
            (Area(0, -1, 10, 10), False),
            (Area(10, 10, 101, 20), False),
            (Area(10, 10, 20, 201), False),
            (Area(101, 10, 120, 20), False),
            (Area(10, 201, 20, 220), False),
        ],
    )
    def test_is_in_screen(self, area, expected):
        assert area.is_in_screen((100, 200)) is expected

    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(10, 10, 20, 20), True),
            (Area(12, 12, 18, 18), True),
            (Area(10, 12, 20, 18), True),
            (Area(12, 10, 18, 20), True),
            (Area(9, 10, 20, 20), False),
            (Area(10, 9, 20, 20), False),
            (Area(10, 10, 21, 20), False),
            (Area(10, 10, 20, 21), False),
            (Area(0, 0, 30, 30), False),
            (Area(15, 15, 25, 25), False),
        ],
    )
    def test_is_in_area(self, area, expected):
        assert area.is_in_area(Area(10, 10, 20, 20)) is expected

    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(10, 20, 30, 40), Area(10, 20, 30, 40)),
            (Area(0, 0, 100, 200), Area(0, 0, 100, 200)),
            (Area(-10, -20, 120, 220), Area(0, 0, 100, 200)),
            (Area(-10, 20, 50, 60), Area(0, 20, 50, 60)),
            (Area(10, -20, 50, 60), Area(10, 0, 50, 60)),
            (Area(10, 20, 150, 60), Area(10, 20, 100, 60)),
            (Area(10, 20, 50, 300), Area(10, 20, 50, 200)),
            (Area(200, 20, 300, 40), Area(100, 20, 100, 40)),
            (Area(-30, -40, -10, -20), Area(0, 0, 0, 0)),
            (Area(-10, -20, 300, 400), Area(0, 0, 100, 200)),
        ],
    )
    def test_limit_in_screen(self, area, expected):
        result = area.limit_in_screen((100, 200))
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(12, 12, 18, 18), Area(12, 12, 18, 18)),
            (Area(10, 10, 20, 20), Area(10, 10, 20, 20)),
            (Area(0, 0, 30, 30), Area(10, 10, 20, 20)),
            (Area(5, 12, 15, 25), Area(10, 12, 15, 20)),
            (Area(15, 5, 25, 15), Area(15, 10, 20, 15)),
            (Area(0, 0, 5, 5), Area(10, 10, 10, 10)),
            (Area(25, 25, 30, 30), Area(20, 20, 20, 20)),
            (Area(0, 12, 15, 18), Area(10, 12, 15, 18)),
            (Area(15, 0, 30, 18), Area(15, 10, 20, 18)),
            (Area(12, 0, 18, 30), Area(12, 10, 18, 20)),
        ],
    )
    def test_limit_in_area(self, area, expected):
        result = area.limit_in_area(Area(10, 10, 20, 20))
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(15, 15, 25, 25), True),
            (Area(12, 12, 18, 18), True),
            (Area(0, 0, 30, 30), True),
            (Area(20, 10, 30, 20), True),
            (Area(10, 20, 20, 30), True),
            (Area(20, 20, 30, 30), True),
            (Area(30, 10, 40, 20), False),
            (Area(0, 10, 5, 20), False),
            (Area(10, 30, 20, 40), False),
            (Area(10, 0, 20, 5), False),
            (Area(21, 21, 30, 30), False),
        ],
    )
    def test_is_intersect_area(self, area, expected):
        assert Area(10, 10, 20, 20).is_intersect_area(area) is expected
        assert area.is_intersect_area(Area(10, 10, 20, 20)) is expected


class TestAreaTransform:
    def test_move(self):
        area = Area(10, 20, 30, 40)
        result = area.move(Point(5, -3))
        assert result == Area(15, 17, 35, 37)
        assert isinstance(result, Area)
        assert area == Area(10, 20, 30, 40)

    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('move_x', 5, Area(15, 20, 35, 40)),
            ('move_x', -5, Area(5, 20, 25, 40)),
            ('move_y', 5, Area(10, 25, 30, 45)),
            ('move_y', -5, Area(10, 15, 30, 35)),
        ],
    )
    def test_move_axis(self, method, value, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, Area)

    def test_move_onto_upperleft(self):
        area = Area(10, 20, 30, 40)
        other = Area(100, 200, 150, 250)
        result = area.move_onto_upperleft(other)
        assert result == Area(110, 220, 130, 240)
        assert result == area.move(other.upperleft)

    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('inset', 2, Area(12, 22, 28, 38)),
            ('inset', 15, Area(25, 35, 15, 25)),
            ('outset', 2, Area(8, 18, 32, 42)),
            ('outset', 15, Area(-5, 5, 45, 55)),
        ],
    )
    def test_inset_and_outset(self, method, value, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('inset_x', 2, Area(12, 20, 28, 40)),
            ('inset_x', 15, Area(25, 20, 15, 40)),
            ('inset_x', -2, Area(8, 20, 32, 40)),
            ('inset_y', 3, Area(10, 23, 30, 37)),
            ('inset_y', 25, Area(10, 45, 30, 15)),
            ('outset_x', 2, Area(8, 20, 32, 40)),
            ('outset_x', 15, Area(-5, 20, 45, 40)),
            ('outset_y', 3, Area(10, 17, 30, 43)),
            ('outset_y', 25, Area(10, -5, 30, 65)),
        ],
    )
    def test_inset_and_outset_axis(self, method, value, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "method, padding, expected",
        [
            ('inset_xy', Point(1, 2), Area(11, 22, 29, 38)),
            ('inset_xy', (1, 2), Area(11, 22, 29, 38)),
            ('outset_xy', Point(1, 2), Area(9, 18, 31, 42)),
            ('outset_xy', (1, 2), Area(9, 18, 31, 42)),
        ],
    )
    def test_inset_and_outset_xy(self, method, padding, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(padding)
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "method, args, expected",
        [
            ('align_left', (5,), Area(5, 20, 25, 40)),
            ('align_right', (50,), Area(30, 20, 50, 40)),
            ('align_top', (5,), Area(10, 5, 30, 25)),
            ('align_bottom', (50,), Area(10, 30, 30, 50)),
            ('align_center_x', (100,), Area(90, 20, 110, 40)),
            ('align_center_y', (200,), Area(10, 190, 30, 210)),
            ('align_center', (100, 200), Area(90, 190, 110, 210)),
        ],
    )
    def test_align(self, method, args, expected):
        area = Area(10, 20, 30, 40)
        result = getattr(area, method)(*args)
        assert result == expected
        assert result.size() == area.size()
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "method, args, expected",
        [
            ('align_center_x', (100,), Area(90, 20, 111, 41)),
            ('align_center_y', (200,), Area(10, 190, 31, 211)),
        ],
    )
    def test_align_center_axis_odd_size_maintains_size(self, method, args, expected):
        area = Area(10, 20, 31, 41)
        result = getattr(area, method)(*args)
        assert result == expected
        assert result.size() == area.size()

    def test_align_center_odd_size(self):
        area = Area(10, 20, 31, 41)
        result = area.align_center(100, 200)
        assert result == Area(90, 190, 110, 210)
        assert result == area.with_center(Point(100, 200))

    def test_align_center_equals_with_center(self):
        area = Area(10, 20, 31, 41)
        assert area.align_center(100, 200) == area.with_center(Point(100, 200))


class TestAreaArithmetic:
    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Area(10, 20, 30, 40), Area(1, 2, 3, 4), Area(11, 22, 33, 44)),
            (Area(10, 20, 30, 40), 3, Area(13, 23, 33, 43)),
        ],
    )
    def test_add(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Area(10, 20, 30, 40), Area(1, 2, 3, 4), Area(9, 18, 27, 36)),
            (Area(10, 20, 30, 40), 3, Area(7, 17, 27, 37)),
        ],
    )
    def test_sub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Area(10, 20, 30, 40), Area(2, 3, 4, 5), Area(20, 60, 120, 200)),
            (Area(10, 20, 30, 40), 2, Area(20, 40, 60, 80)),
        ],
    )
    def test_mul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Area(10, 20, 30, 40), Area(2, 4, 5, 8), AreaFloat(5.0, 5.0, 6.0, 5.0)),
            (Area(10, 20, 30, 40), 2, AreaFloat(5.0, 10.0, 15.0, 20.0)),
        ],
    )
    def test_truediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Area(10, 20, 30, 40), Area(3, 6, 7, 9), Area(3, 3, 4, 4)),
            (Area(10, 20, 30, 40), 3, Area(3, 6, 10, 13)),
        ],
    )
    def test_floordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (Area(10, 20, 30, 40), Area(3, 6, 7, 9), Area(1, 2, 2, 4)),
            (Area(10, 20, 30, 40), 3, Area(1, 2, 0, 1)),
        ],
    )
    def test_mod(self, left, right, expected):
        result = left % right
        assert result == expected
        assert isinstance(result, Area)

    def test_neg_and_abs(self):
        assert -Area(3, -4, 5, -6) == Area(-3, 4, -5, 6)
        assert abs(Area(-3, 4, -5, 6)) == Area(3, 4, 5, 6)
        assert abs(Area(3, -4, 5, -6)) == Area(3, 4, 5, 6)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (5, Area(10, 20, 30, 40), Area(15, 25, 35, 45)),
            (Area(5, 6, 7, 8), Area(2, 3, 4, 5), Area(7, 9, 11, 13)),
        ],
    )
    def test_radd(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (100, Area(10, 20, 30, 40), Area(90, 80, 70, 60)),
            (Area(50, 60, 70, 80), Area(2, 3, 4, 5), Area(48, 57, 66, 75)),
        ],
    )
    def test_rsub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (3, Area(10, 20, 30, 40), Area(30, 60, 90, 120)),
            (Area(3, 4, 5, 6), Area(2, 3, 4, 5), Area(6, 12, 20, 30)),
        ],
    )
    def test_rmul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, Area)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (100, Area(10, 20, 25, 40), AreaFloat(10.0, 5.0, 4.0, 2.5)),
            (Area(100, 200, 300, 400), Area(10, 20, 30, 40), AreaFloat(10.0, 10.0, 10.0, 10.0)),
        ],
    )
    def test_rtruediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (100, Area(9, 7, 12, 13), Area(11, 14, 8, 7)),
            (Area(100, 200, 300, 400), Area(9, 7, 12, 13), Area(11, 28, 25, 30)),
        ],
    )
    def test_rfloordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, Area)

    def test_direct_reverse_area_branches(self):
        assert Area(5, 6, 7, 8).__rsub__(Area(2, 3, 4, 5)) == Area(-3, -3, -3, -3)
        assert Area(2, 4, 5, 8).__rtruediv__(Area(10, 20, 25, 40)) == AreaFloat(5.0, 5.0, 5.0, 5.0)
        assert Area(3, 4, 5, 6).__rfloordiv__(Area(10, 21, 30, 40)) == Area(3, 5, 6, 6)

    def test_subclass_operations_use_area_class(self):
        class AreaChild(Area):
            pass

        area = AreaChild(10, 20, 30, 40)
        assert type(area + Area(1, 2, 3, 4)) is AreaChild
        assert type(area - 1) is AreaChild
        assert type(area * Area(2, 2, 2, 2)) is AreaChild
        assert type(area // 2) is AreaChild
        assert type(area % 3) is AreaChild
        assert type(area / 2) is AreaFloat
        assert type(area.__rsub__(Area(1, 2, 3, 4))) is AreaChild
        assert type(area.__rfloordiv__(Area(100, 200, 300, 400))) is AreaChild


class TestAreaDistance:
    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(15, 15), 0.0),
            (Point(10, 10), 0.0),
            (Point(20, 20), 0.0),
            (Point(5, 15), 5.0),
            (Point(25, 15), 5.0),
            (Point(15, 5), 5.0),
            (Point(15, 25), 5.0),
            (Point(5, 5), math.sqrt(50)),
            (Point(25, 25), math.sqrt(50)),
        ],
    )
    def test_distance_to_point(self, point, expected):
        area = Area(10, 10, 20, 20)
        assert area.distance_to(point) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (Area(15, 15, 25, 25), 0.0),
            (Area(12, 12, 18, 18), 0.0),
            (Area(20, 10, 30, 20), 0.0),
            (Area(25, 10, 30, 20), 5.0),
            (Area(0, 10, 5, 20), 5.0),
            (Area(10, 25, 20, 30), 5.0),
            (Area(10, 0, 20, 5), 5.0),
            (Area(23, 23, 30, 30), math.sqrt(18)),
            (Area(0, 0, 7, 7), math.sqrt(18)),
        ],
    )
    def test_distance_to_area(self, target, expected):
        area = Area(10, 10, 20, 20)
        assert area.distance_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(5, 15), 5),
            (Point(25, 15), 5),
            (Point(15, 15), 0),
            (Point(10, 15), 0),
            (Point(20, 15), 0),
            (Point(15, 100), 0),
        ],
    )
    def test_distance_x_to_point(self, point, expected):
        assert Area(10, 10, 20, 20).distance_x_to(point) == expected

    @pytest.mark.parametrize(
        "target, expected",
        [
            (Area(25, 10, 30, 20), 5),
            (Area(0, 10, 5, 20), 5),
            (Area(15, 25, 25, 30), 0),
            (Area(20, 10, 30, 20), 0),
            (Area(12, 12, 18, 18), 0),
        ],
    )
    def test_distance_x_to_area(self, target, expected):
        assert Area(10, 10, 20, 20).distance_x_to(target) == expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(15, 5), 5),
            (Point(15, 25), 5),
            (Point(15, 15), 0),
            (Point(15, 10), 0),
            (Point(15, 20), 0),
            (Point(100, 15), 0),
        ],
    )
    def test_distance_y_to_point(self, point, expected):
        assert Area(10, 10, 20, 20).distance_y_to(point) == expected

    @pytest.mark.parametrize(
        "target, expected",
        [
            (Area(10, 25, 20, 30), 5),
            (Area(10, 0, 20, 5), 5),
            (Area(25, 15, 30, 25), 0),
            (Area(10, 20, 20, 30), 0),
            (Area(12, 12, 18, 18), 0),
        ],
    )
    def test_distance_y_to_area(self, target, expected):
        assert Area(10, 10, 20, 20).distance_y_to(target) == expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (Point(15, 15), 0),
            (Point(10, 10), 0),
            (Point(5, 15), 5),
            (Point(25, 15), 5),
            (Point(15, 5), 5),
            (Point(15, 25), 5),
            (Point(5, 5), 10),
            (Point(25, 25), 10),
        ],
    )
    def test_manhattan_to_point(self, point, expected):
        assert Area(10, 10, 20, 20).manhattan_to(point) == expected

    @pytest.mark.parametrize(
        "target, expected",
        [
            (Area(15, 15, 25, 25), 0),
            (Area(20, 10, 30, 20), 0),
            (Area(25, 10, 30, 20), 5),
            (Area(0, 10, 5, 20), 5),
            (Area(10, 25, 20, 30), 5),
            (Area(10, 0, 20, 5), 5),
            (Area(23, 23, 30, 30), 6),
            (Area(0, 0, 7, 7), 6),
        ],
    )
    def test_manhattan_to_area(self, target, expected):
        assert Area(10, 10, 20, 20).manhattan_to(target) == expected


class TestAreaToPositive:
    @pytest.mark.parametrize(
        "area, expected",
        [
            (Area(-10, -20, 50, 60), Area(90, 80, 50, 60)),
            (Area(-1, -1, -1, -1), Area(99, 99, 99, 99)),
            (Area(10, 20, -5, -6), Area(10, 20, 95, 94)),
            (Area(-10, 20, 50, -30), Area(90, 20, 50, 70)),
            (Area(0, 0, 50, 50), Area(0, 0, 50, 50)),
            (Area(-10, 20, 50, 60), Area(90, 20, 50, 60)),
            (Area(10, -20, 50, 60), Area(10, 80, 50, 60)),
            (Area(10, 20, 50, 60), Area(10, 20, 50, 60)),
        ],
    )
    def test_to_positive(self, area, expected):
        result = area.to_positive((100, 100))
        assert result == expected
        assert isinstance(result, Area)

    def test_to_positive_returns_self_when_already_positive(self):
        area = Area(10, 20, 30, 40)
        assert area.to_positive((100, 100)) is area


class TestPointFloatStruct:
    """PointFloat is an immutable msgspec Struct with float coordinates"""

    def test_is_msgspec_struct(self):
        assert issubclass(PointFloat, Point)
        assert issubclass(PointFloat, msgspec.Struct)
        assert PointFloat.__struct_fields__ == ('x', 'y')
        assert PointFloat.__annotations__ == {'x': float, 'y': float}
        assert not issubclass(PointFloat, tuple)
        assert PointFloat.__struct_config__.frozen is True
        assert PointFloat.__struct_config__.array_like is True
        assert PointFloat.__struct_config__.cache_hash is True

    def test_construct_positional_and_keyword(self):
        point = PointFloat(1.5, 2.5)
        assert point.x == 1.5
        assert point.y == 2.5
        assert PointFloat(x=1.5, y=2.5) == point
        assert PointFloat(y=2.5, x=1.5) == point

    def test_construct_with_int_values(self):
        point = PointFloat(1, 2)
        assert point == PointFloat(1.0, 2.0)
        assert point.x == 1
        assert point.y == 2
        assert repr(point) == 'PointFloat(1, 2)'

    def test_construct_requires_both_fields(self):
        with pytest.raises(TypeError):
            PointFloat(1.5)

    def test_frozen(self):
        point = PointFloat(1.5, 2.5)
        with pytest.raises(AttributeError):
            point.x = 3.5
        assert point == PointFloat(1.5, 2.5)

    def test_json_array_like_round_trip(self):
        point = PointFloat(1.5, 2.5)
        encoded = msgspec.json.encode(point)
        assert encoded == b'[1.5,2.5]'
        decoded = msgspec.json.decode(encoded, type=PointFloat)
        assert isinstance(decoded, PointFloat)
        assert decoded == point

    def test_json_decode_int_values_to_float(self):
        point = msgspec.json.decode(b'[1,2]', type=PointFloat)
        assert point == PointFloat(1.0, 2.0)
        assert isinstance(point.x, float)
        assert isinstance(point.y, float)
        assert msgspec.json.encode(point) == b'[1.0,2.0]'

    def test_msgpack_array_like_round_trip(self):
        point = PointFloat(1.5, 2.5)
        assert msgspec.msgpack.decode(msgspec.msgpack.encode(point), type=PointFloat) == point

    def test_json_rejects_object_encoding(self):
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(b'{"x": 1.5, "y": 2.5}', type=PointFloat)

    def test_not_tuple_compatible(self):
        point = PointFloat(1.5, 2.5)
        assert not hasattr(PointFloat, '__iter__')
        assert not hasattr(PointFloat, '__len__')
        assert not hasattr(PointFloat, '__getitem__')
        with pytest.raises(TypeError):
            tuple(point)

    def test_repr(self):
        assert repr(PointFloat(1.5, 2.5)) == 'PointFloat(1.5, 2.5)'
        assert str(PointFloat(1.5, 2.5)) == 'PointFloat(1.5, 2.5)'

    def test_equality_and_hash(self):
        point = PointFloat(1.5, 2.5)
        assert point == PointFloat(1.5, 2.5)
        assert point != PointFloat(2.5, 1.5)
        assert point != Point(1, 2)
        assert hash(point) == hash(PointFloat(1.5, 2.5))
        assert {point: 'value'}[PointFloat(1.5, 2.5)] == 'value'


class TestPointFloatFactory:
    def test_zero_and_one(self):
        assert PointFloat.zero() == PointFloat(0.0, 0.0)
        assert PointFloat.one() == PointFloat(1.0, 1.0)
        assert isinstance(PointFloat.zero(), PointFloat)
        assert isinstance(PointFloat.one(), PointFloat)

    def test_new_from_tuple(self):
        point = PointFloat.new((1.5, 2.5))
        assert point == PointFloat(1.5, 2.5)
        assert isinstance(point, PointFloat)

    def test_new_from_point_returns_same_object(self):
        point = PointFloat(1.5, 2.5)
        assert PointFloat.new(point) is point

    def test_new_from_int_point(self):
        point = PointFloat.new(Point(1, 2))
        assert point == PointFloat(1, 2)
        assert isinstance(point, PointFloat)

    @pytest.mark.parametrize("value", [(1.5,), (1.5, 2.5, 3.5), ()])
    def test_new_invalid_tuple(self, value):
        with pytest.raises(TypeError):
            PointFloat.new(value)


class TestPointFloatTransform:
    def test_with_x_and_with_y(self):
        point = PointFloat(1.5, 2.5)
        assert point.with_x(10.5) == PointFloat(10.5, 2.5)
        assert point.with_y(20.5) == PointFloat(1.5, 20.5)
        assert isinstance(point.with_x(10), PointFloat)
        assert isinstance(point.with_y(20), PointFloat)

    @pytest.mark.parametrize(
        "method, args, expected",
        [
            ('move', (PointFloat(1.5, -0.5),), PointFloat(3.0, 2.0)),
            ('move', (Point(1, 2),), PointFloat(2.5, 4.5)),
            ('move_x', (0.5,), PointFloat(2.0, 2.5)),
            ('move_y', (-0.5,), PointFloat(1.5, 2.0)),
        ],
    )
    def test_move(self, method, args, expected):
        point = PointFloat(1.5, 2.5)
        result = getattr(point, method)(*args)
        assert result == expected
        assert isinstance(result, PointFloat)
        assert point == PointFloat(1.5, 2.5)

    def test_point_float_overrides_operations(self):
        point = PointFloat(1.5, 2.5)
        assert type(Point(1, 2).with_x(3)) is Point
        assert type(point.with_x(3.5)) is PointFloat
        assert type(point.move(PointFloat(0.5, 0.5))) is PointFloat
        assert type(point + PointFloat(0.5, 0.5)) is PointFloat
        assert type(point + 1) is PointFloat
        assert type(point - 0.5) is PointFloat
        assert type(point * 2) is PointFloat

    def test_methods_use_point_class_new(self):
        class TrackedPoint(PointFloat):
            calls = []

            @classmethod
            def new(cls, value):
                cls.calls.append(value)
                return super().new(value)

        point = TrackedPoint(1.5, 2.5)
        result = point.move((0.5, 0.5))
        assert result == TrackedPoint(2.0, 3.0)
        assert type(result) is TrackedPoint
        assert point.dot((2.0, 3.5)) == pytest.approx(11.75)
        assert point.cross((2.0, 3.5)) == pytest.approx(0.25)
        assert point.distance_to((4.5, 6.5)) == pytest.approx(5.0)
        assert point.distance_x_to((4.5, 0.0)) == 3.0
        assert point.distance_y_to((0.0, 5.5)) == 3.0
        assert point.manhattan_to((4.5, 6.5)) == pytest.approx(7.0)
        assert TrackedPoint.calls == [
            (0.5, 0.5), (2.0, 3.5), (2.0, 3.5), (4.5, 6.5), (4.5, 0.0), (0.0, 5.5), (4.5, 6.5),
        ]


class TestPointFloatArithmetic:
    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(1.5, 2.5), PointFloat(0.5, 1.5), PointFloat(2.0, 4.0)),
            (PointFloat(1.5, 2.5), 2, PointFloat(3.5, 4.5)),
        ],
    )
    def test_add(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(5.5, 7.5), PointFloat(2.0, 3.5), PointFloat(3.5, 4.0)),
            (PointFloat(5.5, 7.5), 2, PointFloat(3.5, 5.5)),
        ],
    )
    def test_sub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(3.0, 4.0), PointFloat(1.5, 2.0), PointFloat(4.5, 8.0)),
            (PointFloat(3.0, 4.0), 1.5, PointFloat(4.5, 6.0)),
        ],
    )
    def test_mul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(6.0, 8.0), PointFloat(2.0, 4.0), PointFloat(3.0, 2.0)),
            (PointFloat(7.0, 9.0), 2, PointFloat(3.5, 4.5)),
        ],
    )
    def test_truediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(7.0, 9.0), PointFloat(2.0, 4.0), PointFloat(3.0, 2.0)),
            (PointFloat(7.0, 9.0), 2, PointFloat(3.0, 4.0)),
        ],
    )
    def test_floordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(7.5, 9.5), PointFloat(4.0, 5.0), PointFloat(3.5, 4.5)),
            (PointFloat(7.5, 9.5), 4, PointFloat(3.5, 1.5)),
        ],
    )
    def test_mod(self, left, right, expected):
        result = left % right
        assert result == expected
        assert isinstance(result, PointFloat)

    def test_neg_and_abs(self):
        assert -PointFloat(3.5, -4.5) == PointFloat(-3.5, 4.5)
        assert abs(PointFloat(-3.5, 4.5)) == PointFloat(3.5, 4.5)
        assert isinstance(-PointFloat(3.5, -4.5), PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (5.5, PointFloat(1.5, 2.5), PointFloat(7.0, 8.0)),
            (PointFloat(5.5, 6.5), PointFloat(2.0, 3.0), PointFloat(7.5, 9.5)),
        ],
    )
    def test_radd(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (5.5, PointFloat(1.5, 2.5), PointFloat(4.0, 3.0)),
            (PointFloat(5.5, 6.5), PointFloat(2.0, 3.0), PointFloat(3.5, 3.5)),
        ],
    )
    def test_rsub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (3.0, PointFloat(1.5, 2.5), PointFloat(4.5, 7.5)),
            (PointFloat(3.0, 4.0), PointFloat(1.5, 2.0), PointFloat(4.5, 8.0)),
        ],
    )
    def test_rmul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (10.0, PointFloat(2.0, 5.0), PointFloat(5.0, 2.0)),
            (PointFloat(10.0, 20.0), PointFloat(2.0, 4.0), PointFloat(5.0, 5.0)),
        ],
    )
    def test_rtruediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (10.0, PointFloat(3.0, 4.0), PointFloat(3.0, 2.0)),
            (PointFloat(10.0, 21.0), PointFloat(3.0, 4.0), PointFloat(3.0, 5.0)),
        ],
    )
    def test_rfloordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, PointFloat)


class TestPointFloatVector:
    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(3.0, 4.0), 5.0),
            (PointFloat(0.0, 0.0), 0.0),
            (PointFloat(0.3, 0.4), 0.5),
        ],
    )
    def test_magnitude(self, point, expected):
        assert point.magnitude() == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(3.0, 4.0), PointFloat(0.6, 0.8)),
            (PointFloat(-3.0, -4.0), PointFloat(-0.6, -0.8)),
            (PointFloat(5.0, 0.0), PointFloat(1.0, 0.0)),
        ],
    )
    def test_normalize(self, point, expected):
        result = point.normalize()
        assert isinstance(result, PointFloat)
        assert result == expected
        assert result.magnitude() == pytest.approx(1.0)

    def test_normalize_zero(self):
        result = PointFloat(0.0, 0.0).normalize()
        assert result == PointFloat(0.0, 0.0)
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(1.5, 0.5), PointFloat(2.0, 4.0), 5.0),
            (PointFloat(1.5, -0.5), Point(2, -4), 5.0),
        ],
    )
    def test_dot(self, left, right, expected):
        assert left.dot(right) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (PointFloat(1.5, 0.5), PointFloat(2.0, 4.0), 5.0),
            (PointFloat(0.0, 1.0), Point(1, 0), -1.0),
        ],
    )
    def test_cross(self, left, right, expected):
        assert left.cross(right) == pytest.approx(expected)


class TestPointFloatBounds:
    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(0.0, 0.0), True),
            (PointFloat(50.5, 100.5), True),
            (PointFloat(100.5, 200.0), False),
            (PointFloat(-0.5, 0.0), False),
            (PointFloat(0.0, 200.5), False),
        ],
    )
    def test_is_in_screen(self, point, expected):
        assert point.is_in_screen((100, 200)) is expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(10.5, 20.5), True),
            (PointFloat(30.5, 40.5), True),
            (PointFloat(20.5, 30.5), True),
            (PointFloat(10.4, 20.5), False),
            (PointFloat(30.6, 20.5), False),
        ],
    )
    def test_is_in_area(self, point, expected):
        assert point.is_in_area(AreaFloat(10.5, 20.5, 30.5, 40.5)) is expected

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(50.5, 100.5), PointFloat(50.5, 100.5)),
            (PointFloat(-0.5, 100.0), PointFloat(0.0, 100.0)),
            (PointFloat(150.5, 100.0), PointFloat(100.0, 100.0)),
            (PointFloat(50.0, -0.5), PointFloat(50.0, 0.0)),
            (PointFloat(50.0, 250.5), PointFloat(50.0, 200.0)),
        ],
    )
    def test_limit_in_screen(self, point, expected):
        result = point.limit_in_screen((100, 200))
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(20.5, 30.5), PointFloat(20.5, 30.5)),
            (PointFloat(5.5, 30.5), PointFloat(10.5, 30.5)),
            (PointFloat(35.5, 30.5), PointFloat(30.5, 30.5)),
            (PointFloat(20.5, 15.5), PointFloat(20.5, 20.5)),
            (PointFloat(20.5, 45.5), PointFloat(20.5, 40.5)),
        ],
    )
    def test_limit_in_area(self, point, expected):
        result = point.limit_in_area(AreaFloat(10.5, 20.5, 30.5, 40.5))
        assert result == expected
        assert isinstance(result, PointFloat)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(-10.5, -20.5), PointFloat(89.5, 79.5)),
            (PointFloat(-1.0, -1.0), PointFloat(99.0, 99.0)),
            (PointFloat(50.5, 60.5), PointFloat(50.5, 60.5)),
            (PointFloat(50.5, -1.0), PointFloat(50.5, 99.0)),
        ],
    )
    def test_to_positive(self, point, expected):
        result = point.to_positive((100, 100))
        assert result == expected
        assert isinstance(result, PointFloat)

    def test_to_positive_returns_self_when_already_positive(self):
        point = PointFloat(50.5, 60.5)
        assert point.to_positive((100, 100)) is point


class TestPointFloatDistance:
    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (PointFloat(0.5, 0.5), PointFloat(3.0, 4.5), 4.716990566028302),
            (PointFloat(3.0, 4.5), PointFloat(0.5, 0.5), 4.716990566028302),
            (PointFloat(1.0, 1.0), PointFloat(1.0, 1.0), 0.0),
        ],
    )
    def test_distance_to_point(self, point, target, expected):
        assert point.distance_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(15.0, 15.0), 0.0),
            (PointFloat(5.5, 15.0), 4.5),
            (PointFloat(24.5, 15.0), 4.5),
            (PointFloat(5.5, 5.5), math.sqrt(2 * 4.5 ** 2)),
        ],
    )
    def test_distance_to_area(self, point, expected):
        assert point.distance_to(AreaFloat(10.0, 10.0, 20.0, 20.0)) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (PointFloat(1.5, 10.0), PointFloat(4.5, 20.0), 3.0),
            (PointFloat(2.5, 10.0), Point(2, 20), 0.5),
        ],
    )
    def test_distance_x_to_point(self, point, target, expected):
        assert point.distance_x_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(5.5, 100.0), 4.5),
            (PointFloat(24.5, 0.0), 4.5),
            (PointFloat(15.5, 100.0), 0.0),
        ],
    )
    def test_distance_x_to_area(self, point, expected):
        assert point.distance_x_to(AreaFloat(10.0, 10.0, 20.0, 20.0)) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (PointFloat(10.0, 1.5), PointFloat(20.0, 4.5), 3.0),
            (PointFloat(10.0, 2.5), Point(20, 2), 0.5),
        ],
    )
    def test_distance_y_to_point(self, point, target, expected):
        assert point.distance_y_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(100.0, 5.5), 4.5),
            (PointFloat(0.0, 24.5), 4.5),
            (PointFloat(100.0, 15.5), 0.0),
        ],
    )
    def test_distance_y_to_area(self, point, expected):
        assert point.distance_y_to(AreaFloat(10.0, 10.0, 20.0, 20.0)) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, target, expected",
        [
            (PointFloat(0.5, 0.5), PointFloat(3.0, 4.5), 6.5),
            (PointFloat(1.5, 2.5), Point(2, 2), 1.0),
        ],
    )
    def test_manhattan_to_point(self, point, target, expected):
        assert point.manhattan_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(15.0, 15.0), 0.0),
            (PointFloat(5.5, 15.0), 4.5),
            (PointFloat(24.5, 15.0), 4.5),
            (PointFloat(5.5, 5.5), 9.0),
        ],
    )
    def test_manhattan_to_area(self, point, expected):
        assert point.manhattan_to(AreaFloat(10.0, 10.0, 20.0, 20.0)) == pytest.approx(expected)


class TestAreaFloatStruct:
    """AreaFloat is an immutable msgspec Struct with float coordinates"""

    def test_is_msgspec_struct(self):
        assert issubclass(AreaFloat, Area)
        assert issubclass(AreaFloat, msgspec.Struct)
        assert AreaFloat.__struct_fields__ == ('x1', 'y1', 'x2', 'y2')
        assert AreaFloat.__annotations__ == {
            'x1': float, 'y1': float, 'x2': float, 'y2': float,
        }
        assert not issubclass(AreaFloat, tuple)
        assert AreaFloat.__struct_config__.frozen is True
        assert AreaFloat.__struct_config__.array_like is True
        assert AreaFloat.__struct_config__.cache_hash is True

    def test_construct_positional_and_keyword(self):
        area = AreaFloat(1.5, 2.5, 3.5, 4.5)
        assert (area.x1, area.y1, area.x2, area.y2) == (1.5, 2.5, 3.5, 4.5)
        assert area == AreaFloat(x1=1.5, y1=2.5, x2=3.5, y2=4.5)
        assert area == AreaFloat(y2=4.5, x2=3.5, y1=2.5, x1=1.5)

    def test_construct_with_int_values(self):
        area = AreaFloat(1, 2, 3, 4)
        assert area == AreaFloat(1.0, 2.0, 3.0, 4.0)
        assert (area.x1, area.y1, area.x2, area.y2) == (1, 2, 3, 4)
        assert repr(area) == 'AreaFloat(1, 2, 3, 4)'

    def test_construct_requires_all_fields(self):
        with pytest.raises(TypeError):
            AreaFloat(1.5, 2.5, 3.5)

    def test_frozen(self):
        area = AreaFloat(1.5, 2.5, 3.5, 4.5)
        with pytest.raises(AttributeError):
            area.x1 = 5.5
        assert area == AreaFloat(1.5, 2.5, 3.5, 4.5)

    def test_json_array_like_round_trip(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        encoded = msgspec.json.encode(area)
        assert encoded == b'[10.5,20.5,30.5,40.5]'
        decoded = msgspec.json.decode(encoded, type=AreaFloat)
        assert isinstance(decoded, AreaFloat)
        assert decoded == area

    def test_json_decode_int_values_to_float(self):
        area = msgspec.json.decode(b'[1,2,3,4]', type=AreaFloat)
        assert area == AreaFloat(1.0, 2.0, 3.0, 4.0)
        assert all(isinstance(value, float) for value in (area.x1, area.y1, area.x2, area.y2))

    def test_msgpack_array_like_round_trip(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        assert msgspec.msgpack.decode(msgspec.msgpack.encode(area), type=AreaFloat) == area

    def test_json_rejects_object_encoding(self):
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(b'{"x1": 1.5, "y1": 2.5, "x2": 3.5, "y2": 4.5}', type=AreaFloat)

    def test_not_tuple_compatible(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        assert not hasattr(AreaFloat, '__iter__')
        assert not hasattr(AreaFloat, '__len__')
        assert not hasattr(AreaFloat, '__getitem__')
        with pytest.raises(TypeError):
            tuple(area)

    def test_repr(self):
        assert repr(AreaFloat(10.5, 20.5, 30.5, 40.5)) == 'AreaFloat(10.5, 20.5, 30.5, 40.5)'
        assert str(AreaFloat(10.5, 20.5, 30.5, 40.5)) == 'AreaFloat(10.5, 20.5, 30.5, 40.5)'

    def test_equality_and_hash(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        assert area == AreaFloat(10.5, 20.5, 30.5, 40.5)
        assert area != AreaFloat(10.5, 20.5, 30.5, 40.6)
        assert area != Area(10, 20, 30, 40)
        assert hash(area) == hash(AreaFloat(10.5, 20.5, 30.5, 40.5))
        assert {area: 'value'}[AreaFloat(10.5, 20.5, 30.5, 40.5)] == 'value'


class TestAreaFloatFactoryAndConversion:
    def test_zero_and_one(self):
        assert AreaFloat.zero() == AreaFloat(0.0, 0.0, 0.0, 0.0)
        assert AreaFloat.one() == AreaFloat(1.0, 1.0, 1.0, 1.0)
        assert isinstance(AreaFloat.zero(), AreaFloat)
        assert isinstance(AreaFloat.one(), AreaFloat)

    def test_new_from_tuple(self):
        area = AreaFloat.new((1.5, 2.5, 3.5, 4.5))
        assert area == AreaFloat(1.5, 2.5, 3.5, 4.5)
        assert isinstance(area, AreaFloat)

    def test_new_from_area_returns_same_object(self):
        area = AreaFloat(1.5, 2.5, 3.5, 4.5)
        assert AreaFloat.new(area) is area

    def test_new_accepts_area_and_tuple_subclasses(self):
        class AreaChild(AreaFloat):
            pass

        class TupleChild(tuple):
            pass

        area = AreaChild(1.5, 2.5, 3.5, 4.5)
        assert AreaFloat.new(area) is area
        assert AreaFloat.new(TupleChild((1.5, 2.5, 3.5, 4.5))) == AreaFloat(1.5, 2.5, 3.5, 4.5)

    def test_new_from_int_area(self):
        area = AreaFloat.new(Area(1, 2, 3, 4))
        assert area == AreaFloat(1, 2, 3, 4)
        assert isinstance(area, AreaFloat)

    @pytest.mark.parametrize("value", [(1.5, 2.5, 3.5), (1.5, 2.5, 3.5, 4.5, 5.5), ()])
    def test_new_invalid_tuple(self, value):
        with pytest.raises(TypeError):
            AreaFloat.new(value)

    @pytest.mark.parametrize(
        "xywh, expected",
        [
            ((1.5, 2.5, 10.0, 20.0), AreaFloat(1.5, 2.5, 11.5, 22.5)),
            ((0.0, 0.0, 0.0, 0.0), AreaFloat(0.0, 0.0, 0.0, 0.0)),
            ((-5.5, -6.5, 10.0, 20.0), AreaFloat(-5.5, -6.5, 4.5, 13.5)),
        ],
    )
    def test_from_xywh(self, xywh, expected):
        result = AreaFloat.from_xywh(xywh)
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(1.5, 2.5, 11.5, 22.5), (1.5, 2.5, 10.0, 20.0)),
            (AreaFloat(0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0)),
            (AreaFloat(-5.5, -6.5, 4.5, 13.5), (-5.5, -6.5, 10.0, 20.0)),
        ],
    )
    def test_to_xywh(self, area, expected):
        assert area.to_xywh() == expected

    def test_xywh_round_trip(self):
        area = AreaFloat(10.5, 20.5, 30.5, 50.5)
        assert AreaFloat.from_xywh(area.to_xywh()) == area

    @pytest.mark.parametrize(
        "size, expected",
        [
            ((100.5, 200.5), AreaFloat(0.0, 0.0, 100.5, 200.5)),
            ((0.0, 0.0), AreaFloat(0.0, 0.0, 0.0, 0.0)),
            ((-10.5, -20.5), AreaFloat(0.0, 0.0, -10.5, -20.5)),
        ],
    )
    def test_from_size(self, size, expected):
        result = AreaFloat.from_size(size)
        assert result == expected
        assert isinstance(result, AreaFloat)


class TestAreaFloatFields:
    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('with_x1', 5.5, AreaFloat(5.5, 20.5, 30.5, 40.5)),
            ('with_y1', 5.5, AreaFloat(10.5, 5.5, 30.5, 40.5)),
            ('with_x2', 50.5, AreaFloat(10.5, 20.5, 50.5, 40.5)),
            ('with_y2', 60.5, AreaFloat(10.5, 20.5, 30.5, 60.5)),
        ],
    )
    def test_with_boundary(self, method, value, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, AreaFloat)

    def test_corner_points(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        assert area.upperleft == PointFloat(10.5, 20.5)
        assert area.upperright == PointFloat(30.5, 20.5)
        assert area.bottomleft == PointFloat(10.5, 40.5)
        assert area.bottomright == PointFloat(30.5, 40.5)
        for corner in (
            area.upperleft, area.upperright, area.bottomleft, area.bottomright,
        ):
            assert isinstance(corner, PointFloat)

    @pytest.mark.parametrize(
        "method, point, expected",
        [
            ('with_upperleft', PointFloat(5.5, 6.5), AreaFloat(5.5, 6.5, 25.5, 26.5)),
            ('with_upperright', PointFloat(50.5, 6.5), AreaFloat(30.5, 6.5, 50.5, 26.5)),
            ('with_bottomleft', PointFloat(5.5, 60.5), AreaFloat(5.5, 40.5, 25.5, 60.5)),
            ('with_bottomright', PointFloat(50.5, 60.5), AreaFloat(30.5, 40.5, 50.5, 60.5)),
        ],
    )
    def test_with_corner(self, method, point, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(point)
        assert result == expected
        assert isinstance(result, AreaFloat)
        assert result.size() == area.size()

    @pytest.mark.parametrize(
        "area, point, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), PointFloat(100.0, 200.0), AreaFloat(90.0, 190.0, 110.0, 210.0)),
            (AreaFloat(10.5, 20.5, 31.5, 41.5), PointFloat(100.0, 200.0), AreaFloat(89.5, 189.5, 110.5, 210.5)),
            (AreaFloat(0.0, 0.0, 1.0, 1.0), PointFloat(0.0, 0.0), AreaFloat(-0.5, -0.5, 0.5, 0.5)),
        ],
    )
    def test_with_center(self, area, point, expected):
        result = area.with_center(point)
        assert result == expected
        assert isinstance(result, AreaFloat)
        assert result.size() == area.size()

    @pytest.mark.parametrize(
        "area, expected_size, expected_center",
        [
            (AreaFloat(10.0, 20.0, 30.0, 40.0), PointFloat(20.0, 20.0), PointFloat(20.0, 30.0)),
            (AreaFloat(10.0, 20.0, 31.0, 41.0), PointFloat(21.0, 21.0), PointFloat(20.5, 30.5)),
            (AreaFloat(0.0, 0.0, 0.0, 0.0), PointFloat(0.0, 0.0), PointFloat(0.0, 0.0)),
            (AreaFloat(10.5, 20.5, 20.5, 30.5), PointFloat(10.0, 10.0), PointFloat(15.5, 25.5)),
        ],
    )
    def test_size_and_center(self, area, expected_size, expected_center):
        assert area.size() == expected_size
        assert area.center() == expected_center
        assert isinstance(area.size(), PointFloat)
        assert isinstance(area.center(), PointFloat)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(0.0, 0.0, 1.0, 1.0), True),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), True),
            (AreaFloat(10.0, 20.0, 10.5, 20.5), True),
            (AreaFloat(0.0, 0.0, 0.0, 1.0), False),
            (AreaFloat(0.0, 0.0, 1.0, 0.0), False),
            (AreaFloat(10.0, 10.0, 5.0, 20.0), False),
            (AreaFloat(10.0, 10.0, 20.0, 5.0), False),
        ],
    )
    def test_valid(self, area, expected):
        assert area.valid is expected


class TestAreaFloatBounds:
    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(0.0, 0.0, 100.0, 200.0), True),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), True),
            (AreaFloat(-0.5, 0.0, 10.0, 10.0), False),
            (AreaFloat(0.0, -0.5, 10.0, 10.0), False),
            (AreaFloat(10.0, 10.0, 100.5, 20.0), False),
            (AreaFloat(10.0, 10.0, 20.0, 200.5), False),
        ],
    )
    def test_is_in_screen(self, area, expected):
        assert area.is_in_screen((100, 200)) is expected

    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(10.5, 10.5, 20.5, 20.5), True),
            (AreaFloat(12.5, 12.5, 18.5, 18.5), True),
            (AreaFloat(9.5, 10.5, 20.5, 20.5), False),
            (AreaFloat(10.5, 10.5, 21.5, 20.5), False),
            (AreaFloat(15.0, 15.0, 25.0, 25.0), False),
        ],
    )
    def test_is_in_area(self, area, expected):
        assert area.is_in_area(AreaFloat(10.5, 10.5, 20.5, 20.5)) is expected

    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(10.5, 20.5, 30.5, 40.5)),
            (AreaFloat(-10.5, -20.5, 120.0, 220.0), AreaFloat(0.0, 0.0, 100.0, 200.0)),
            (AreaFloat(-10.5, 20.5, 50.0, 60.0), AreaFloat(0.0, 20.5, 50.0, 60.0)),
            (AreaFloat(10.0, 20.0, 150.5, 60.0), AreaFloat(10.0, 20.0, 100.0, 60.0)),
            (AreaFloat(-30.0, -40.0, -10.0, -20.0), AreaFloat(0.0, 0.0, 0.0, 0.0)),
        ],
    )
    def test_limit_in_screen(self, area, expected):
        result = area.limit_in_screen((100, 200))
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(12.5, 12.5, 18.5, 18.5), AreaFloat(12.5, 12.5, 18.5, 18.5)),
            (AreaFloat(0.0, 0.0, 30.0, 30.0), AreaFloat(10.5, 10.5, 20.5, 20.5)),
            (AreaFloat(5.5, 12.5, 15.5, 25.5), AreaFloat(10.5, 12.5, 15.5, 20.5)),
            (AreaFloat(15.5, 5.5, 25.5, 15.5), AreaFloat(15.5, 10.5, 20.5, 15.5)),
        ],
    )
    def test_limit_in_area(self, area, expected):
        result = area.limit_in_area(AreaFloat(10.5, 10.5, 20.5, 20.5))
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(15.0, 15.0, 25.0, 25.0), True),
            (AreaFloat(12.0, 12.0, 18.0, 18.0), True),
            (AreaFloat(20.5, 10.0, 30.5, 20.0), False),
            (AreaFloat(25.0, 10.0, 30.0, 20.0), False),
            (AreaFloat(0.0, 10.0, 5.0, 20.0), False),
        ],
    )
    def test_is_intersect_area(self, area, expected):
        assert AreaFloat(10.0, 10.0, 20.0, 20.0).is_intersect_area(area) is expected


class TestAreaFloatTransform:
    def test_methods_use_area_class_and_point_class_new(self):
        class TrackedArea(AreaFloat):
            calls = []

            @classmethod
            def new(cls, value):
                cls.calls.append(value)
                return super().new(value)

        area = TrackedArea(10.5, 20.5, 30.5, 40.5)
        result = area.with_center((100.5, 200.5))
        assert result == TrackedArea(90.5, 190.5, 110.5, 210.5)
        assert type(result) is TrackedArea
        assert area.is_in_area((10.5, 20.5, 50.5, 60.5))
        assert area.is_intersect_area((20.5, 30.5, 40.5, 50.5))
        assert area.limit_in_area((12.5, 22.5, 18.5, 28.5)) == TrackedArea(12.5, 22.5, 18.5, 28.5)
        assert area.move((0.5, 0.5)) == TrackedArea(11.0, 21.0, 31.0, 41.0)
        assert area.move_onto_upperleft((100.5, 200.5, 150.5, 250.5)) == TrackedArea(111.0, 221.0, 131.0, 241.0)
        assert area.distance_to((50.5, 50.5, 60.5, 60.5)) == pytest.approx(math.sqrt(500))
        assert area.distance_x_to((50.5, 20.5, 60.5, 60.5)) == 20.0
        assert area.distance_y_to((10.5, 50.5, 30.5, 60.5)) == 10.0
        assert area.manhattan_to((50.5, 50.5, 60.5, 60.5)) == pytest.approx(30.0)
        assert TrackedArea.calls == [
            (10.5, 20.5, 50.5, 60.5),
            (20.5, 30.5, 40.5, 50.5),
            (12.5, 22.5, 18.5, 28.5),
            (100.5, 200.5, 150.5, 250.5),
            (50.5, 50.5, 60.5, 60.5),
            (50.5, 20.5, 60.5, 60.5),
            (10.5, 50.5, 30.5, 60.5),
            (50.5, 50.5, 60.5, 60.5),
        ]

    def test_move(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = area.move(PointFloat(5.5, -3.5))
        assert result == AreaFloat(16.0, 17.0, 36.0, 37.0)
        assert isinstance(result, AreaFloat)
        assert area == AreaFloat(10.5, 20.5, 30.5, 40.5)

    def test_move_with_int_point(self):
        result = AreaFloat(10.5, 20.5, 30.5, 40.5).move(Point(5, -3))
        assert result == AreaFloat(15.5, 17.5, 35.5, 37.5)
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('move_x', 5.5, AreaFloat(16.0, 20.5, 36.0, 40.5)),
            ('move_x', -0.5, AreaFloat(10.0, 20.5, 30.0, 40.5)),
            ('move_y', 5.5, AreaFloat(10.5, 26.0, 30.5, 46.0)),
            ('move_y', -0.5, AreaFloat(10.5, 20.0, 30.5, 40.0)),
        ],
    )
    def test_move_axis(self, method, value, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, AreaFloat)

    def test_move_onto_upperleft(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        other = AreaFloat(100.5, 200.5, 150.5, 250.5)
        result = area.move_onto_upperleft(other)
        assert result == AreaFloat(111.0, 221.0, 131.0, 241.0)
        assert result == area.move(other.upperleft)

    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('inset', 2.5, AreaFloat(13.0, 23.0, 28.0, 38.0)),
            ('outset', 2.5, AreaFloat(8.0, 18.0, 33.0, 43.0)),
            ('inset', 15.0, AreaFloat(25.5, 35.5, 15.5, 25.5)),
            ('outset', 15.0, AreaFloat(-4.5, 5.5, 45.5, 55.5)),
        ],
    )
    def test_inset_and_outset(self, method, value, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "method, value, expected",
        [
            ('inset_x', 1.5, AreaFloat(12.0, 20.5, 29.0, 40.5)),
            ('inset_x', 15.0, AreaFloat(25.5, 20.5, 15.5, 40.5)),
            ('inset_y', 2.5, AreaFloat(10.5, 23.0, 30.5, 38.0)),
            ('inset_y', 25.0, AreaFloat(10.5, 45.5, 30.5, 15.5)),
            ('outset_x', 1.5, AreaFloat(9.0, 20.5, 32.0, 40.5)),
            ('outset_x', 15.0, AreaFloat(-4.5, 20.5, 45.5, 40.5)),
            ('outset_y', 2.5, AreaFloat(10.5, 18.0, 30.5, 43.0)),
            ('outset_y', 25.0, AreaFloat(10.5, -4.5, 30.5, 65.5)),
        ],
    )
    def test_inset_and_outset_axis(self, method, value, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(value)
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "method, padding, expected",
        [
            ('inset_xy', PointFloat(1.5, 2.5), AreaFloat(12.0, 23.0, 29.0, 38.0)),
            ('inset_xy', (1.5, 2.5), AreaFloat(12.0, 23.0, 29.0, 38.0)),
            ('outset_xy', PointFloat(1.5, 2.5), AreaFloat(9.0, 18.0, 32.0, 43.0)),
            ('outset_xy', (1.5, 2.5), AreaFloat(9.0, 18.0, 32.0, 43.0)),
        ],
    )
    def test_inset_and_outset_xy(self, method, padding, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(padding)
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "method, args, expected",
        [
            ('align_left', (5.5,), AreaFloat(5.5, 20.5, 25.5, 40.5)),
            ('align_right', (50.5,), AreaFloat(30.5, 20.5, 50.5, 40.5)),
            ('align_top', (5.5,), AreaFloat(10.5, 5.5, 30.5, 25.5)),
            ('align_bottom', (50.5,), AreaFloat(10.5, 30.5, 30.5, 50.5)),
            ('align_center_x', (100.5,), AreaFloat(90.5, 20.5, 110.5, 40.5)),
            ('align_center_y', (200.5,), AreaFloat(10.5, 190.5, 30.5, 210.5)),
            ('align_center', (100.5, 200.5), AreaFloat(90.5, 190.5, 110.5, 210.5)),
        ],
    )
    def test_align(self, method, args, expected):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        result = getattr(area, method)(*args)
        assert result == expected
        assert result.size() == area.size()
        assert isinstance(result, AreaFloat)

    def test_align_center_odd_size_maintains_size(self):
        area = AreaFloat(10.0, 20.0, 31.0, 41.0)
        for result in (
            area.align_center_x(100.0),
            area.align_center_y(200.0),
            area.align_center(100.0, 200.0),
            area.with_center(PointFloat(100.0, 200.0)),
        ):
            assert result.size() == area.size()
            assert isinstance(result, AreaFloat)
        assert area.align_center(100.0, 200.0).center() == PointFloat(100.0, 200.0)


class TestAreaFloatArithmetic:
    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(1.5, 2.5, 3.5, 4.5), AreaFloat(12.0, 23.0, 34.0, 45.0)),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), 2.5, AreaFloat(13.0, 23.0, 33.0, 43.0)),
        ],
    )
    def test_add(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(1.5, 2.5, 3.5, 4.5), AreaFloat(9.0, 18.0, 27.0, 36.0)),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), 2.5, AreaFloat(8.0, 18.0, 28.0, 38.0)),
        ],
    )
    def test_sub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(2.0, 0.5, 2.0, 0.5), AreaFloat(21.0, 10.25, 61.0, 20.25)),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), 2.0, AreaFloat(21.0, 41.0, 61.0, 81.0)),
        ],
    )
    def test_mul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(2.0, 4.0, 5.0, 8.0), AreaFloat(5.25, 5.125, 6.1, 5.0625)),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), 2.0, AreaFloat(5.25, 10.25, 15.25, 20.25)),
        ],
    )
    def test_truediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(3.0, 6.0, 7.0, 9.0), AreaFloat(3.0, 3.0, 4.0, 4.0)),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), 2.0, AreaFloat(5.0, 10.0, 15.0, 20.0)),
        ],
    )
    def test_floordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(3.0, 6.0, 7.0, 9.0), AreaFloat(1.5, 2.5, 2.5, 4.5)),
            (AreaFloat(10.5, 20.5, 30.5, 40.5), 3.0, AreaFloat(1.5, 2.5, 0.5, 1.5)),
        ],
    )
    def test_mod(self, left, right, expected):
        result = left % right
        assert result == expected
        assert isinstance(result, AreaFloat)

    def test_neg_and_abs(self):
        assert -AreaFloat(3.5, -4.5, 5.5, -6.5) == AreaFloat(-3.5, 4.5, -5.5, 6.5)
        assert abs(AreaFloat(-3.5, 4.5, -5.5, 6.5)) == AreaFloat(3.5, 4.5, 5.5, 6.5)
        assert abs(AreaFloat(3.5, -4.5, 5.5, -6.5)) == AreaFloat(3.5, 4.5, 5.5, 6.5)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (2.5, AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(13.0, 23.0, 33.0, 43.0)),
            (AreaFloat(5.5, 6.5, 7.5, 8.5), AreaFloat(2.5, 3.5, 4.5, 5.5), AreaFloat(8.0, 10.0, 12.0, 14.0)),
        ],
    )
    def test_radd(self, left, right, expected):
        result = left + right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (100.0, AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(89.5, 79.5, 69.5, 59.5)),
            (AreaFloat(50.5, 60.5, 70.5, 80.5), AreaFloat(2.5, 3.5, 4.5, 5.5), AreaFloat(48.0, 57.0, 66.0, 75.0)),
        ],
    )
    def test_rsub(self, left, right, expected):
        result = left - right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (2.0, AreaFloat(10.5, 20.5, 30.5, 40.5), AreaFloat(21.0, 41.0, 61.0, 81.0)),
            (AreaFloat(3.0, 4.0, 5.0, 6.0), AreaFloat(2.0, 3.0, 4.0, 5.0), AreaFloat(6.0, 12.0, 20.0, 30.0)),
        ],
    )
    def test_rmul(self, left, right, expected):
        result = left * right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (100.0, AreaFloat(2.0, 4.0, 5.0, 8.0), AreaFloat(50.0, 25.0, 20.0, 12.5)),
            (AreaFloat(100.0, 200.0, 300.0, 400.0), AreaFloat(10.0, 20.0, 30.0, 40.0), AreaFloat(10.0, 10.0, 10.0, 10.0)),
        ],
    )
    def test_rtruediv(self, left, right, expected):
        result = left / right
        assert result == expected
        assert isinstance(result, AreaFloat)

    @pytest.mark.parametrize(
        "left, right, expected",
        [
            (100.0, AreaFloat(3.0, 6.0, 7.0, 9.0), AreaFloat(33.0, 16.0, 14.0, 11.0)),
            (AreaFloat(100.0, 200.0, 300.0, 400.0), AreaFloat(3.0, 6.0, 7.0, 9.0), AreaFloat(33.0, 33.0, 42.0, 44.0)),
        ],
    )
    def test_rfloordiv(self, left, right, expected):
        result = left // right
        assert result == expected
        assert isinstance(result, AreaFloat)

    def test_direct_reverse_area_branches(self):
        assert AreaFloat(5.5, 6.5, 7.5, 8.5).__rsub__(AreaFloat(2.5, 3.5, 4.5, 5.5)) == AreaFloat(-3.0, -3.0, -3.0, -3.0)
        assert AreaFloat(2.5, 4.5, 5.5, 8.5).__rtruediv__(AreaFloat(10.5, 20.5, 25.5, 40.5)) == AreaFloat(4.2, 4.555555555555555, 4.636363636363637, 4.764705882352941)
        assert AreaFloat(3.5, 4.5, 5.5, 6.5).__rfloordiv__(AreaFloat(10.5, 21.5, 30.5, 40.5)) == AreaFloat(3.0, 4.0, 5.0, 6.0)


class TestAreaFloatDistance:
    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(15.0, 15.0), 0.0),
            (PointFloat(5.5, 15.0), 4.5),
            (PointFloat(24.5, 15.0), 4.5),
            (PointFloat(5.5, 5.5), math.sqrt(2 * 4.5 ** 2)),
        ],
    )
    def test_distance_to_point(self, point, expected):
        area = AreaFloat(10.0, 10.0, 20.0, 20.0)
        assert area.distance_to(point) == pytest.approx(expected)
        assert point.distance_to(area) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (AreaFloat(15.0, 15.0, 25.0, 25.0), 0.0),
            (AreaFloat(25.0, 10.0, 30.0, 20.0), 5.0),
            (AreaFloat(0.0, 10.0, 5.0, 20.0), 5.0),
            (AreaFloat(10.0, 25.0, 20.0, 30.0), 5.0),
            (AreaFloat(23.0, 23.0, 30.0, 30.0), math.sqrt(18)),
        ],
    )
    def test_distance_to_area(self, target, expected):
        area = AreaFloat(10.0, 10.0, 20.0, 20.0)
        assert area.distance_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(5.5, 15.0), 4.5),
            (PointFloat(24.5, 15.0), 4.5),
            (PointFloat(15.5, 15.0), 0.0),
        ],
    )
    def test_distance_x_to_point(self, point, expected):
        assert AreaFloat(10.0, 10.0, 20.0, 20.0).distance_x_to(point) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (AreaFloat(25.0, 10.0, 30.0, 20.0), 5.0),
            (AreaFloat(0.0, 10.0, 5.0, 20.0), 5.0),
            (AreaFloat(15.0, 25.0, 25.0, 30.0), 0.0),
        ],
    )
    def test_distance_x_to_area(self, target, expected):
        assert AreaFloat(10.0, 10.0, 20.0, 20.0).distance_x_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(15.0, 5.5), 4.5),
            (PointFloat(15.0, 24.5), 4.5),
            (PointFloat(15.0, 15.5), 0.0),
        ],
    )
    def test_distance_y_to_point(self, point, expected):
        assert AreaFloat(10.0, 10.0, 20.0, 20.0).distance_y_to(point) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (AreaFloat(10.0, 25.0, 20.0, 30.0), 5.0),
            (AreaFloat(10.0, 0.0, 20.0, 5.0), 5.0),
            (AreaFloat(25.0, 15.0, 30.0, 25.0), 0.0),
        ],
    )
    def test_distance_y_to_area(self, target, expected):
        assert AreaFloat(10.0, 10.0, 20.0, 20.0).distance_y_to(target) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "point, expected",
        [
            (PointFloat(15.0, 15.0), 0.0),
            (PointFloat(5.5, 15.0), 4.5),
            (PointFloat(24.5, 15.0), 4.5),
            (PointFloat(5.5, 5.5), 9.0),
        ],
    )
    def test_manhattan_to_point(self, point, expected):
        area = AreaFloat(10.0, 10.0, 20.0, 20.0)
        assert area.manhattan_to(point) == pytest.approx(expected)
        assert point.manhattan_to(area) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (AreaFloat(15.0, 15.0, 25.0, 25.0), 0.0),
            (AreaFloat(25.0, 10.0, 30.0, 20.0), 5.0),
            (AreaFloat(0.0, 10.0, 5.0, 20.0), 5.0),
            (AreaFloat(23.0, 23.0, 30.0, 30.0), 6.0),
        ],
    )
    def test_manhattan_to_area(self, target, expected):
        assert AreaFloat(10.0, 10.0, 20.0, 20.0).manhattan_to(target) == pytest.approx(expected)


class TestAreaFloatToPositive:
    @pytest.mark.parametrize(
        "area, expected",
        [
            (AreaFloat(-10.5, -20.5, 50.5, 60.5), AreaFloat(89.5, 79.5, 50.5, 60.5)),
            (AreaFloat(-1.0, -1.0, -1.0, -1.0), AreaFloat(99.0, 99.0, 99.0, 99.0)),
            (AreaFloat(10.0, 20.0, -5.0, -6.0), AreaFloat(10.0, 20.0, 95.0, 94.0)),
            (AreaFloat(10.5, 20.5, 50.5, 60.5), AreaFloat(10.5, 20.5, 50.5, 60.5)),
        ],
    )
    def test_to_positive(self, area, expected):
        result = area.to_positive((100, 100))
        assert result == expected
        assert isinstance(result, AreaFloat)

    def test_to_positive_returns_self_when_already_positive(self):
        area = AreaFloat(10.5, 20.5, 30.5, 40.5)
        assert area.to_positive((100, 100)) is area


class TestPointAreaInteraction:
    def test_point_and_area_distance_agree(self):
        area = Area(10, 10, 20, 20)
        point = Point(5, 5)
        assert point.distance_to(area) == area.distance_to(point)
        assert point.distance_x_to(area) == area.distance_x_to(point)
        assert point.distance_y_to(area) == area.distance_y_to(point)
        assert point.manhattan_to(area) == area.manhattan_to(point)

    def test_point_and_area_corners(self):
        area = Area(10, 20, 30, 40)
        for corner in (
            area.upperleft, area.upperright, area.bottomleft, area.bottomright,
        ):
            assert corner.is_in_area(area)

    def test_area_and_point_are_distinct_types(self):
        assert Area(1, 2, 3, 4) != Point(1, 2)
        assert Point(1, 2) != Area(1, 2, 1, 2)


class TestGenericParameters:
    def test_point_generic_parameterization(self):
        base = PointFloat.__orig_bases__[0]
        assert get_origin(base) is Point
        assert get_args(base) == (float,)
        assert len(Point.__parameters__) == 1

    def test_area_generic_parameterization(self):
        base = AreaFloat.__orig_bases__[0]
        assert get_origin(base) is Area
        assert get_args(base) == (float,)
        assert len(Area.__parameters__) == 1
