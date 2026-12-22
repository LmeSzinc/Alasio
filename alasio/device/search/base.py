import re
from dataclasses import dataclass

from alasio.device.serialstr import SerialStr
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_text
from alasio.ext.path.calc import joinpath, normpath, to_posix


def vbox_file_to_serial(file: str) -> str:
    """
    Args:
        file: Path to vbox file

    Returns:
        str: serial such as `127.0.0.1:5555`
    """
    # <Forwarding name="port2" proto="1" hostip="127.0.0.1" hostport="62026" guestport="5555"/>
    regex = re.compile('<*?hostport="(.*?)".*?guestport="5555"/>', re.M)
    try:
        file = atomic_read_text(file, errors='ignore')
    except FileNotFoundError:
        return ''
    res = regex.search(file)
    if res:
        return f'127.0.0.1:{res.group(1)}'
    else:
        return ''


def remove_duplicated_path(paths):
    """
    Args:
        paths (list[T]):

    Returns:
        list[T]:
    """
    paths = sorted(set(paths))
    dic = {}
    for path in paths:
        dic.setdefault(path.lower(), path)
    return list(dic.values())


def flatten_list(nested: "list[list[T]]") -> "list[T]":
    result = []
    for row in nested:
        result += row
    return result


class EmuType:
    # Values here must match those in argument.yaml EmulatorInfo.Emulator.option
    NoxPlayer = 'NoxPlayer'
    NoxPlayer64 = 'NoxPlayer64'
    NoxPlayerFamily = [NoxPlayer, NoxPlayer64]

    BlueStacks4 = 'BlueStacks4'
    BlueStacks5 = 'BlueStacks5'
    BlueStacks4HyperV = 'BlueStacks4HyperV'
    BlueStacks5HyperV = 'BlueStacks5HyperV'
    BlueStacksFamily = [BlueStacks4, BlueStacks5]

    LDPlayer3 = 'LDPlayer3'
    LDPlayer4 = 'LDPlayer4'
    LDPlayer9 = 'LDPlayer9'
    LDPlayer14 = 'LDPlayer14'
    LDPlayerFamily = [LDPlayer3, LDPlayer4, LDPlayer9, LDPlayer14]

    MuMuPlayer = 'MuMuPlayer'
    MuMuPlayerX = 'MuMuPlayerX'
    MuMuPlayer12 = 'MuMuPlayer12'
    MuMuPlayerFamily = [MuMuPlayer, MuMuPlayerX, MuMuPlayer12]

    MEmuPlayer = 'MEmuPlayer'


class EmuStr(PathStr):
    @classmethod
    def new(cls, path):
        """
        Create an EmuStr object from a path, normalizing Windows separators

        Emulator paths come from Windows only sources, the command line of a
        process and the registry, so they use '\\' whatever host parses them.
        normpath() keeps a backslash on posix, where it is a valid character of
        a file name, and emutype() splits on '/', so the separators are
        converted here instead of relying on the host platform.

        Args:
            path (str): Path string

        Returns:
            EmuStr: Normalized path string
        """
        return cls(normpath(to_posix(path)))

    def emutype(self) -> str:
        """
        Returns:
            str: Emulator type, such as Emulator.NoxPlayer
        """
        folder, _, exe = self.rpartition('/')
        folder, _, dir1 = folder.rpartition('/')
        folder, _, dir2 = folder.rpartition('/')
        exe = exe.lower()
        dir1 = dir1.lower()
        dir2 = dir2.lower()
        if exe == 'nox.exe':
            if dir2 == 'nox':
                return EmuType.NoxPlayer
            elif dir2 == 'nox64':
                return EmuType.NoxPlayer64
            else:
                return EmuType.NoxPlayer
        if exe == 'bluestacks.exe':
            if dir1 in ['bluestacks', 'bluestacks_cn']:
                return EmuType.BlueStacks4
            elif dir1 in ['bluestacks_nxt', 'bluestacks_nxt_cn']:
                return EmuType.BlueStacks5
            else:
                return EmuType.BlueStacks4
        if exe == 'hd-player.exe':
            if dir1 in ['bluestacks', 'bluestacks_cn']:
                return EmuType.BlueStacks4
            elif dir1 in ['bluestacks_nxt', 'bluestacks_nxt_cn']:
                return EmuType.BlueStacks5
            else:
                return EmuType.BlueStacks5
        if exe == 'dnplayer.exe':
            if dir1 == 'ldplayer':
                return EmuType.LDPlayer3
            elif dir1 == 'ldplayer4':
                return EmuType.LDPlayer4
            elif dir1 == 'ldplayer9':
                return EmuType.LDPlayer9
            elif dir1 == 'ldplayer14':
                return EmuType.LDPlayer14
            else:
                return EmuType.LDPlayer3
        if exe == 'nemuplayer.exe':
            if dir2 == 'nemu':
                return EmuType.MuMuPlayer
            elif dir2 == 'nemu9':
                return EmuType.MuMuPlayerX
            else:
                return EmuType.MuMuPlayer
        if exe in ['mumuplayer.exe', 'mumunxmain.exe']:
            return EmuType.MuMuPlayer12
        if exe == 'memu.exe':
            return EmuType.MEmuPlayer

        return ''

    def iter_single_from_multi(self) -> str:
        """
        Convert a string that might be a multi-instance manager to its single instance executable.

        Yields:
            str: Path to emulator executable
        """
        folder, _, exe = self.rpartition('/')
        if exe == 'HD-MultiInstanceManager.exe':
            yield joinpath(folder, 'HD-Player.exe')
            yield joinpath(folder, 'Bluestacks.exe')
        elif exe == 'MultiPlayerManager.exe':
            yield joinpath(folder, 'Nox.exe')
        elif exe == 'dnmultiplayer.exe':
            yield joinpath(folder, 'dnplayer.exe')
        elif exe == 'NemuMultiPlayer.exe':
            yield joinpath(folder, 'NemuPlayer.exe')
        elif exe == 'MuMuMultiPlayer.exe':
            yield joinpath(folder, 'MuMuPlayer.exe')
        elif exe == 'MuMuManager.exe':
            yield joinpath(folder, 'MuMuPlayer.exe')
        elif exe == 'MEmuConsole.exe':
            yield joinpath(folder, 'MEmu.exe')

    def single_to_console(self: str) -> str:
        """
        Convert a string that might be a single instance executable to its console.
        Emulators can only have one possible console, so it's return

        Returns:
            str: Path to emulator console
        """
        folder, _, exe = self.rpartition('/')
        if exe == 'MuMuPlayer.exe':
            return joinpath(folder, 'MuMuManager.exe')
        # MuMuPlayer12 5.0
        elif exe == 'MuMuNxMain.exe':
            return joinpath(folder, 'MuMuManager.exe')
        elif 'LDPlayer.exe' in exe:
            return joinpath(folder, 'ldconsole.exe')
        elif exe == 'dnplayer.exe':
            return joinpath(folder, 'ldconsole.exe')
        elif exe == 'Bluestacks.exe':
            return joinpath(folder, 'bsconsole.exe')
        elif exe == 'MEmu.exe':
            return joinpath(folder, 'memuc.exe')
        return ''


@dataclass
class EmulatorInstance:
    # Serial for adb connection
    serial: str
    # Emulator instance name, used for start/stop emulator
    name: str
    # Path to emulator .exe
    path: EmuStr

    def __str__(self):
        return f'{self.emutype}(serial="{self.serial}", name="{self.name}", path="{self.path}")'

    @cached_property
    def emutype(self) -> str:
        """
        Returns:
            str: Emulator type, such as Emulator.NoxPlayer
        """
        return self.path.emutype()

    def __eq__(self, other):
        if isinstance(other, str) and self.emutype == other:
            return True
        if isinstance(other, list) and self.emutype in other:
            return True
        if isinstance(other, EmulatorInstance):
            # Compare the fields, so equality stays consistent with __hash__:
            # two instances of the same emulator type but with a different
            # name or serial are two different instances
            return (
                self.serial == other.serial
                and self.name == other.name
                and self.path == other.path
            )
        return super().__eq__(other)

    def __hash__(self):
        return hash(str(self))

    def __bool__(self):
        return True

    @cached_property
    def MuMuPlayer12_id(self):
        """
        Convert MuMu 12 instance name to instance id.
        Example names:
            MuMuPlayer-12.0-3
            MuMuPlayerGlobal-12.0-0
            MuMuPlayer-15.0-0
            YXArkNights-12.0-1
            EGTapTap-12.0-1

        Returns:
            int: Instance ID, or None if this is not a MuMu 12 instance
        """
        res = re.search(r'MuMuPlayer(?:Global)?-(?:12\.0|15\.0)-(\d+)', self.name)
        if res:
            return int(res.group(1))
        res = re.search(r'YXArkNights-(?:12\.0|15\.0)-(\d+)', self.name)
        if res:
            return int(res.group(1))
        res = re.search(r'EGTapTap-(?:12\.0|15\.0)-(\d+)', self.name)
        if res:
            return int(res.group(1))

        return None

    @cached_property
    def LDPlayer_id(self):
        """
        Convert LDPlayer instance name to instance id.
        Example names:
            leidian0
            leidian1

        Returns:
            int: Instance ID, or None if this is not a LDPlayer instance
        """
        res = re.search(r'leidian(\d+)', self.name)
        if res:
            return int(res.group(1))

        return None


class EmulatorSearchBase:
    """
    Abstract base class, all classes to search emulators should implement these methods
    """

    @staticmethod
    def iter_running_emulator():
        """
        Yields:
            str: Path to emulator executables, may contains duplicate values
        """
        return

    @cached_property
    def all_emulators(self) -> "list[EmuStr]":
        """
        Get all emulators installed on current computer.
        """
        return []

    @cached_property
    def all_emulator_instances(self) -> "list[EmulatorInstance]":
        """
        Get all emulator instances installed on current computer.
        """
        return []

    @cached_property
    def all_emulator_serials(self) -> "list[str]":
        """
        Get all possible serials on current computer.
        """
        out = []
        for emulator in self.all_emulator_instances:
            out.append(emulator.serial)
            # Also add serial like `emulator-5554`
            port_serial, emu_serial = SerialStr.get_serial_pair(emulator.serial)
            if emu_serial:
                out.append(emu_serial)
        return out

    @cached_property
    def all_adb_binaries(self) -> "list[PathStr]":
        """
        Get all adb binaries of emulators on current computer.
        """
        return []

    def clear_emulator_cache(self):
        cached_property.pop(self, 'all_emulators')
        cached_property.pop(self, 'all_emulator_instances')
        cached_property.pop(self, 'all_emulator_serials')
        cached_property.pop(self, 'all_adb_binaries')
