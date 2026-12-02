"""Validate an existing admitted process lock; never create or replace it."""
from pathlib import Path
import stat

from .network_observation_database import _absolute, _private
from .boot_identity import same_file


def check_process_lock(value, uid, *, name, live=True):
    # Each caller gives the one file name of its own lock.
    if (type(name) is not str or not name.endswith('.lock') or Path(name).name != name
            or type(value) is not dict or set(value)!={'path','device','inode'}
            or type(value['path']) is not str or not Path(value['path']).is_absolute()
            or str(Path(value['path']))!=value['path'] or Path(value['path']).name!=name
            or type(value['device']) is not int or value['device']<0
            or type(value['inode']) is not int or value['inode']<1):
        raise ValueError
    if not live:
        return
    path=_absolute(value['path'])
    _private(path.parent.lstat(),directory=True,owner_uid=uid)
    info=path.lstat()
    _private(info,owner_uid=uid)
    if not same_file(info,value['inode']):
        raise ValueError
    for parent in path.parent.parents:
        info=parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022
                and not (info.st_uid==0 and info.st_mode & stat.S_ISVTX)):
            raise ValueError
