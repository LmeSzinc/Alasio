from alasio.logger import logger


def test_logger_bind():
    """
    Test logger.bind() behavior.
    """
    with logger.mock_capture_writer() as capture:
        # 1. Base logger should not have bound values
        logger.info("Message 1")
        assert capture.concat() == 'INFO | Message 1\n'
        capture.clear()

        # 2. Bound logger should have the value
        bound = logger.bind(user="alice")
        bound.info("Message 2")
        # Note: If this fails, it means bind() did not preserve the mock writer
        assert capture.concat() == "INFO | Message 2, user='alice'\n"
        capture.clear()

        # 3. Base logger should still not have the value
        logger.info("Message 3")
        assert capture.concat() == 'INFO | Message 3\n'
        capture.clear()

        # 4. Multiple binds
        deeper = bound.bind(action="login")
        deeper.info("Message 4")
        assert capture.concat() == "INFO | Message 4, user='alice', action='login'\n"
        capture.clear()

        # 5. Overwriting bound values
        overwritten = deeper.bind(user="bob")
        overwritten.info("Message 5")
        assert capture.concat() == "INFO | Message 5, user='bob', action='login'\n"
        capture.clear()


def test_logger_unbind():
    """
    Test logger.unbind() behavior.
    """
    with logger.mock_capture_writer() as capture:
        bound = logger.bind(user="alice", action="login", session=123)
        bound.info("Message 1")
        assert capture.concat() == "INFO | Message 1, user='alice', action='login', session=123\n"
        capture.clear()

        # 1. Unbind one key
        unbound_one = bound.unbind("session")
        unbound_one.info("Message 2")
        assert capture.concat() == "INFO | Message 2, user='alice', action='login'\n"
        capture.clear()

        # 2. Unbind multiple keys
        unbound_multi = bound.unbind("user", "action")
        unbound_multi.info("Message 3")
        assert capture.concat() == 'INFO | Message 3, session=123\n'
        capture.clear()

        # 3. Unbind non-existent key (should not raise error)
        unbound_none = bound.unbind("non_existent")
        unbound_none.info("Message 4")
        assert capture.concat() == "INFO | Message 4, user='alice', action='login', session=123\n"


def test_bind_affects_backend():
    """
    Test that bound values are correctly passed to the backend.
    """
    with logger.mock_capture_writer() as capture:
        bound = logger.bind(user="alice", status="active")
        bound.info("System check")

        assert capture.concat() == "INFO | System check, user='alice', status='active'\n"


def test_bind_with_formatting():
    """
    Test bind() together with positional formatting.
    """
    with logger.mock_capture_writer() as capture:
        bound = logger.bind(app="alasio")
        bound.info("User {name} logged in", name="alice")

        assert capture.concat() == "INFO | User alice logged in, app='alasio'\n"
