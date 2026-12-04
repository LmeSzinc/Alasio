"""
Some fake devices share this package: one speaks the adb transport over a
socket, one answers services in memory, and a process wrapper runs the socket
device in an interpreter of its own.

Import the layer a test needs, not the package: `fake_adbd.socket` for a
device on a port, `fake_adbd.memory` for a device without one,
`fake_adbd.model` for the service semantics both of them share and
`fake_adbd.process` for the process wrapper. Nothing is re-exported here, so
a module that only needs the service model never starts a listener.
"""
