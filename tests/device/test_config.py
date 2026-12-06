import threading

import msgspec

import alasio.config.alasio.device_model as device_model
from alasio.config.base import BatchSetContext, TemporaryContext
from alasio.device.config import DeviceConfig
from alasio.logger import logger

# Groups that `DeviceConfig` flattens into `Group_Arg` attributes
BIND_GROUPS = ('Emulator', 'EmulatorInfo', 'Error', 'Optimization')


class EmulatorGroup(msgspec.Struct):
    Serial: str = 'auto'
    ScreenshotMethod: str = 'auto'
    ControlMethod: str = 'auto'
    ScreenshotDedithering: bool = False
    AdbRestart: bool = False


class EmulatorInfoGroup(msgspec.Struct):
    Emulator: str = 'auto'
    Name: str = ''
    Path: str = ''


class ErrorGroup(msgspec.Struct):
    HandleError: bool = True
    SaveError: bool = True
    OnePushConfig: str = 'provider: null'
    ScreenshotLength: int = 1


class OptimizationGroup(msgspec.Struct):
    ScreenshotInterval: float = 0.3
    CombatScreenshotInterval: float = 1.0
    TaskHoardingDuration: int = 0
    WhenTaskQueueEmpty: str = 'goto_main'


class MockConfig:
    """
    Fixture for DeviceConfig forwarding semantics.

    Fields here are not required to match `device_model`; the consistency
    between `DeviceConfig` and the real model is covered by
    `TestModelConsistency`.
    """

    def __init__(self):
        self.config_name = 'template'
        self.Emulator = EmulatorGroup(
            Serial='127.0.0.1:5555',
            ScreenshotMethod='ADB',
            ControlMethod='ADB',
            ScreenshotDedithering=True,
            AdbRestart=True
        )
        self.EmulatorInfo = EmulatorInfoGroup(
            Emulator='NoxPlayer',
            Name='Nox',
            Path='C:/Nox'
        )
        self.Error = ErrorGroup(
            HandleError=False,
            SaveError=False,
            OnePushConfig='provider: telegram',
            ScreenshotLength=5
        )
        self.Optimization = OptimizationGroup(
            ScreenshotInterval=0.5,
            CombatScreenshotInterval=2.0,
            TaskHoardingDuration=10,
            WhenTaskQueueEmpty='stay_there'
        )
        self.save_count = 0
        self.auto_save = True
        self._local = threading.local()
        self._local.batch_depth = 0
        self._override_backup = {}

    def save(self):
        self.save_count += 1

    def batch_set(self):
        return BatchSetContext(self)

    def override(self, **kwargs):
        prev_config = {}
        for key, value in kwargs.items():
            if '_' in key:
                group, arg = key.split('_', 1)
                group_obj = getattr(self, group)
                prev_config[key] = getattr(group_obj, arg)
                # Save original value if not already saved
                if (group, arg) not in self._override_backup:
                    self._override_backup[(group, arg)] = prev_config[key]
                setattr(group_obj, arg, value)
        return prev_config, {}

    def override_clear(self):
        for (group, arg), old_val in self._override_backup.items():
            group_obj = getattr(self, group)
            setattr(group_obj, arg, old_val)
        self._override_backup.clear()

    def temporary(self, **kwargs):
        return TemporaryContext(self, **kwargs)


class TestModelConsistency:
    """
    `DeviceConfig` declares attributes statically; these cases pin them to the
    real device model so drift fails the test suite instead of staying silent.
    """

    def test_bind_keys_match_model_fields(self):
        """
        Every bound key maps to a model field, and every model field is bound.
        """
        bind_keys = DeviceConfig()._device_bind_keys
        expected = {
            (group, field)
            for group in BIND_GROUPS
            for field in getattr(device_model, group).__struct_fields__
        }
        assert set(bind_keys.values()) == expected
        for group, field in expected:
            assert bind_keys[f'{group}_{field}'] == (group, field)

    def test_bind_defaults_match_model_defaults(self):
        """
        A bare construction uses the default values declared in the model.
        """
        device_config = DeviceConfig()
        for group in BIND_GROUPS:
            group_cls = getattr(device_model, group)
            defaults = group_cls()
            for field in group_cls.__struct_fields__:
                name = f'{group}_{field}'
                assert getattr(device_config, name) == getattr(defaults, field)

    def test_emulator_info_string_defaults(self):
        """
        Name and Path default to empty strings, not None.
        """
        device_config = DeviceConfig()
        assert device_config.EmulatorInfo_Name == ''
        assert device_config.EmulatorInfo_Path == ''


class TestDeviceConfig:
    def test_bare_construct(self):
        """
        Test that DeviceConfig can be bare constructed
        """
        _ = DeviceConfig()

    def test_from_config_loading(self):
        """
        Test that DeviceConfig.from_config correctly loads values from AlasioConfigBase
        """
        mock_config = MockConfig()
        device_config = DeviceConfig.from_config(mock_config)

        # Check some loaded values
        assert device_config.Emulator_Serial == '127.0.0.1:5555'
        assert device_config.Error_HandleError is False
        assert device_config.Optimization_ScreenshotInterval == 0.5
        assert device_config.EmulatorInfo_Emulator == 'NoxPlayer'

    def test_broadcast_to_config(self):
        """
        Test that setting attributes on DeviceConfig broadcasts changes to AlasioConfigBase
        """
        mock_config = MockConfig()
        device_config = DeviceConfig.from_config(mock_config)

        # Change value on device_config
        device_config.Emulator_Serial = '127.0.0.1:62001'
        # Verify it's broadcasted to mock_config
        assert mock_config.Emulator.Serial == '127.0.0.1:62001'

        # Change another value
        device_config.Optimization_ScreenshotInterval = 0.1
        assert mock_config.Optimization.ScreenshotInterval == 0.1

        # Change a boolean value
        device_config.Error_HandleError = True
        assert mock_config.Error.HandleError is True

    def test_no_broadcast_without_config(self):
        """
        Test that DeviceConfig does not broadcast if self.config is None
        """
        mock_config = MockConfig()
        device_config = DeviceConfig()

        # device_config.config is None by default (based on current implementation)
        with logger.mock_capture_writer() as capture:
            device_config.Emulator_Serial = '127.0.0.1:62001'

            # Value in mock_config should remain unchanged
            assert mock_config.Emulator.Serial == '127.0.0.1:5555'
            # Should log a warning
            assert capture.fd.any_contains("DeviceConfig: Failed to proxy setattr, config is None")

    def test_internal_attribute_no_broadcast(self):
        """
        Test that internal attributes or non-bind keys are not broadcasted
        """
        mock_config = MockConfig()
        device_config = DeviceConfig.from_config(mock_config)

        # DEVICE_OVER_HTTP is not in _device_bind_keys
        device_config.DEVICE_OVER_HTTP = True
        assert device_config.DEVICE_OVER_HTTP is True
        # No group for this, so no broadcast (and no crash)

        # _config is internal
        device_config._some_internal = 123
        assert device_config._some_internal == 123

    def test_missing_group_in_config(self):
        """
        Test handling of missing groups in the provided config
        """

        class IncompleteConfig:
            def __init__(self):
                self.config_name = 'template'
                # Missing Emulator group
                self.Error = ErrorGroup(HandleError=True)
                self.Optimization = OptimizationGroup(ScreenshotInterval=0.3)
                self.EmulatorInfo = EmulatorInfoGroup(Emulator='auto')

        with logger.mock_capture_writer() as capture:
            incomplete_config = IncompleteConfig()
            device_config = DeviceConfig.from_config(incomplete_config)

            # Should log warnings during from_config
            assert capture.fd.any_contains('DeviceConfig.from_config: Missing key in config "Emulator.Serial"')

            # Now test broadcast to missing group
            capture.clear()
            device_config.Emulator_Serial = '127.0.0.1:5555'
            assert capture.fd.any_contains('DeviceConfig: Failed to proxy setattr, missing key in config "Emulator.Serial"')

    def test_batch_set(self):
        """
        Test that DeviceConfig.batch_set correctly proxies to AlasioConfigBase.batch_set
        """
        mock_config = MockConfig()
        device_config = DeviceConfig.from_config(mock_config)

        # MockConfig.save is not called by DeviceConfig directly,
        # but AlasioConfigBase.register_modify usually triggers save().
        # In our MockConfig, we don't have register_modify,
        # but DeviceConfig calls setattr on mock_config.Emulator which is a msgspec.Struct.
        # msgspec.Struct doesn't trigger anything on setattr by default.

        # However, DeviceConfig.batch_set calls mock_config.batch_set()
        with device_config.batch_set():
            device_config.Emulator_Serial = '127.0.0.1:62001'
            device_config.Optimization_ScreenshotInterval = 0.1
            # save_count should still be 0 because we are in batch_set
            assert mock_config.save_count == 0

        # After exiting batch_set, save_count should be 1
        assert mock_config.save_count == 1
        assert mock_config.Emulator.Serial == '127.0.0.1:62001'
        assert mock_config.Optimization.ScreenshotInterval == 0.1

    def test_batch_set_no_config(self):
        """
        Test that DeviceConfig.batch_set handles missing config gracefully
        """
        device_config = DeviceConfig()
        with logger.mock_capture_writer() as capture:
            with device_config.batch_set():
                device_config.Emulator_Serial = '127.0.0.1:62001'

            assert capture.fd.any_contains('DeviceConfig: Failed to proxy')

    def test_override(self):
        """
        Test that DeviceConfig.override correctly proxies to AlasioConfigBase.override
        """
        mock_config = MockConfig()
        device_config = DeviceConfig.from_config(mock_config)

        # Initial value
        assert device_config.Emulator_Serial == '127.0.0.1:5555'

        # Override
        device_config.override(Emulator_Serial='127.0.0.1:62001')

        # Value should be changed in both
        assert mock_config.Emulator.Serial == '127.0.0.1:62001'
        # Note: device_config attributes are not automatically updated unless from_config is called again
        # or if we implement a way to sync them.
        # But wait, DeviceConfig attributes are just values copied in from_config.
        # If we change mock_config, device_config won't know unless it's a proxy.
        # In current implementation, DeviceConfig attributes are NOT proxies to AlasioConfigBase.
        # They are just values. BroadCast only goes from DeviceConfig -> AlasioConfigBase.

        # However, if we call override on device_config, it proxies to mock_config.
        # If we want device_config to reflect the change, we might need to update it.
        # But the request is just to "add proxy for override and temporary".

        assert mock_config.Emulator.Serial == '127.0.0.1:62001'

    def test_override_clear(self):
        """
        Test that DeviceConfig.override_clear correctly clears overrides
        """
        mock_config = MockConfig()
        device_config = DeviceConfig.from_config(mock_config)

        assert mock_config.Emulator.Serial == '127.0.0.1:5555'

        # Override
        device_config.override(Emulator_Serial='127.0.0.1:62001')
        assert mock_config.Emulator.Serial == '127.0.0.1:62001'

        # Clear
        device_config.override_clear()
        assert mock_config.Emulator.Serial == '127.0.0.1:5555'

    def test_override_clear_no_config(self):
        """
        Test override_clear when DeviceConfig has no underlying config
        """
        device_config = DeviceConfig()
        # Should log a warning but not crash
        with logger.mock_capture_writer() as capture:
            device_config.override_clear()
            assert capture.fd.any_contains('DeviceConfig: Failed to proxy override_clear')
