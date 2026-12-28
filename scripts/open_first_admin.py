"""The first company administrator of a Community Edition world, in place of the synthetic member.

``scripts/dezk_open.py install --admin-email`` passes ``--administrator`` to the open launcher. On the first
start the launcher makes that administrator's account, membership and computer, so the world has its
launch owner, and issues one owner set-up link (``tenancy.first_administrator``). It writes the link path
once to a root-only file in the state root; the installer prints it and removes the file. A later start
finds the pinned membership and makes nothing, unless the operator asked for a new link with the
request file, while the administrator has not set a password. A second request file removes the authenticator of an
administrator who lost it.

The install takes no synthetic member and no member password. These are application guards.
"""
import os
from urllib.parse import urlencode

from workspaces.firecracker import Owner, ProviderDenied
from workspaces.edition import launch_edition_of

PIN = 'first-administrator'
LINK_FILE = 'operator/first-administrator-link'
REISSUE_FILE = 'operator/reissue-first-administrator'
RESET_FILE = 'operator/reset-first-administrator-authenticator'


def wanted(args, pinned):
    """Whether this open start serves a first administrator in place of the synthetic member."""
    if launch_edition_of(args) != 'open':
        return False
    return bool(getattr(args, 'administrator', None)) or bool(pinned.durable and (pinned.directory / PIN).exists())


def operator_account(user_model, username):
    """The install operator staff account, made with no usable password when the world has none."""
    user = user_model.objects.filter(username=username).first()
    if user is None:
        user = user_model(username=username, is_staff=True, is_active=True)
        user.set_unusable_password()
        user.save()
    elif not user.is_staff or not user.is_active:
        raise ProviderDenied('The install operator account must be an active staff account.')
    return user


def _write_link(state, secret):
    from django.urls import reverse
    location = state / LINK_FILE
    location.parent.mkdir(mode=0o700, exist_ok=True)
    location.unlink(missing_ok=True)
    descriptor = os.open(location, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(reverse('password-invitation') + '?' + urlencode({'invitation': secret}) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def provision_owner(experiment, args, pinned, organization, *, user_model, membership_model, workspace_model):
    """The world's launch owner: ``(owners, members, principal_names)`` with the first administrator."""
    from tenancy.enrollment import EnrollmentDenied
    from tenancy import first_administrator
    pin = pinned.directory / PIN
    if pin.exists():
        member = membership_model.objects.select_related('user').get(pk=pin.read_text().strip(),
                                                                     organization=organization)
        workspace = workspace_model.objects.get(subject=member)
        request = experiment.state / REISSUE_FILE
        if request.exists():
            request.unlink()
            try:
                _write_link(experiment.state, first_administrator.reissue(
                    member, operator=operator_account(user_model, args.operator_account)))
            except EnrollmentDenied as exc:
                print(f'No new set-up link: {exc}', flush=True)
        request = experiment.state / RESET_FILE
        if request.exists():
            request.unlink()
            removed = first_administrator.reset_authenticator(
                member, operator=operator_account(user_model, args.operator_account))
            print('The authenticator of the first administrator is removed.' if removed
                  else 'The first administrator has no authenticator.', flush=True)
    else:
        if not args.administrator:
            raise ProviderDenied('The first start of an open world names its first administrator.')
        try:
            member, workspace, secret = first_administrator.provision(
                organization, email=args.administrator, operator=operator_account(user_model, args.operator_account))
        except EnrollmentDenied as exc:
            raise ProviderDenied(f'The first administrator could not be made: {exc}') from None
        _write_link(experiment.state, secret)
        pinned.value(PIN, lambda: str(member.pk))
    return ([Owner(organization.pk, member.pk, workspace.pk)], [(member.user, member, workspace)],
            [member.user.get_username()])
