"""Owner-only profile permissions on Windows ACL-capable fixed drives."""

from pathlib import Path

import ntsecuritycon
import pywintypes
import win32api
import win32con
import win32file
import win32security


def current_user() -> object:
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return sid
    finally:
        token.Close()


def is_private_filesystem(root: Path) -> bool:
    try:
        return bool(
            win32file.GetDriveType(root.anchor) == win32con.DRIVE_FIXED
            and win32api.GetVolumeInformation(root.anchor)[3] & win32con.FILE_PERSISTENT_ACLS
        )
    except pywintypes.error:
        return False


def make_private_directory(path: Path) -> None:
    user = current_user()
    acl = win32security.ACL()
    acl.AddAccessAllowedAceEx(
        win32security.ACL_REVISION,
        win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE,
        ntsecuritycon.FILE_ALL_ACCESS,
        user,
    )
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    descriptor = attributes.SECURITY_DESCRIPTOR
    descriptor.SetSecurityDescriptorOwner(user, False)
    descriptor.SetSecurityDescriptorDacl(True, acl, False)
    flag = win32security.SE_DACL_PROTECTED
    descriptor.SetSecurityDescriptorControl(flag, flag)
    try:
        win32file.CreateDirectory(str(path), attributes)
    except pywintypes.error as exc:
        raise OSError("Could not create a private Windows directory.") from exc


def is_owner_only(path: Path, *, directory: bool) -> bool:
    try:
        descriptor = win32security.GetNamedSecurityInfo(
            str(path),
            win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
        )
    except pywintypes.error:
        return False
    user = current_user()
    if descriptor.GetSecurityDescriptorOwner() != user:
        return False
    acl = descriptor.GetSecurityDescriptorDacl()
    if acl is None or acl.GetAceCount() != 1:
        return False
    (kind, flags), mask, sid = acl.GetAce(0)
    if kind != win32security.ACCESS_ALLOWED_ACE_TYPE or sid != user:
        return False
    if mask != ntsecuritycon.FILE_ALL_ACCESS:
        return False
    control, _ = descriptor.GetSecurityDescriptorControl()
    return not directory or bool(
        control & win32security.SE_DACL_PROTECTED
        and flags & win32con.OBJECT_INHERIT_ACE
        and flags & win32con.CONTAINER_INHERIT_ACE
        and not flags & win32con.INHERIT_ONLY_ACE
    )
