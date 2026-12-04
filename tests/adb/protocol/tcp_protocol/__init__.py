"""
Tests of the tcp transport of the adb protocol.

The module under test is `alasio.adb.protocol.tcp_protocol`. The files of this
package split its checks by subject:

- `test_stream` the stream object: buffering, back pressure and acknowledgement
- `test_message` the bytes of one message: header, checksum and validation
- `test_checksum` the version of the connection that makes the checksum optional
- `test_connect` the handshake, the address and the failures of a connect
- `test_connection` opening, writing and closing a stream
- `test_round_trip` a client against a device on a port, end to end
- `test_disconnect` the teardown of a connection and the release of a descriptor
- `test_lifecycle` an owner that keeps one client: drop, reconnect and retry
- `test_process` a device in a process of its own, over a real tcp connection

`helpers` holds the stand-ins and the message tools the files share.
"""
