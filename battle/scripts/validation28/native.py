"""Read-only 1.3.2 x86_64 shared-memory probe, confined to trusted server.

Layout: src/lib/ViZDoomSharedMemory.h SMGameState prefix / SMInputState.
CMD_BT is updated only by G_ReadDemoTiccmd in this release: it stays zero
in live PLAYER mode and MUST NOT be interpreted as executed input. We retain
it as a negative probe result. get_last_action is also only an input cache.
GAME_STATIC_SEED is an initial seed, not the current RNG stream state.
No engine mutation.
"""
import ctypes as c
import mmap
import platform
from pathlib import Path


class Header(c.Structure):
    _fields_ = [('version', c.c_uint), ('version_string', c.c_char * 16),
                ('size', c.c_size_t), ('offsets', c.c_size_t * 7),
                ('sizes', c.c_size_t * 7), ('writable', c.c_bool * 7),
                ('game_tic', c.c_uint), ('game_state', c.c_int),
                ('game_action', c.c_int), ('static_seed', c.c_uint)]


class Input(c.Structure):
    _fields_ = [('buttons', c.c_double * 43), ('available', c.c_bool * 43),
                ('maximum', c.c_double * 5), ('command', c.c_double * 43)]


def read_native(instance):
    if platform.machine() not in ('x86_64', 'AMD64') or c.sizeof(c.c_size_t) != 8 or c.sizeof(Input) != 776:
        raise RuntimeError('probe supports only the verified x86_64 ABI')
    with (Path('/dev/shm') / ('ViZDoomSM' + instance)).open('rb') as stream:
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as memory:
            header = Header.from_buffer_copy(memory)
            if not bytes(header.version_string).startswith(b'1.3.2') or header.sizes[1] != c.sizeof(Input):
                raise RuntimeError('unrecognized ViZDoom shared memory layout')
            offset = header.offsets[1]
            if offset + c.sizeof(Input) > len(memory):
                raise RuntimeError('input region out of bounds')
            inputs = Input.from_buffer_copy(memory, offset)
            return {'native_game_tic': header.game_tic, 'static_seed': header.static_seed,
                    'command': list(inputs.command[:20]) + list(inputs.command[38:43]),
                    'submitted_buttons': list(inputs.buttons)}
