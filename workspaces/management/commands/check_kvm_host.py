import fcntl
import os
import shutil

from django.core.management.base import BaseCommand, CommandError


KVM_GET_API_VERSION = 0xAE00
SUPPORTED_KVM_API_VERSION = 12


def get_kvm_api_version():
    try:
        fd = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        return fcntl.ioctl(fd, KVM_GET_API_VERSION, 0)
    except OSError:
        return None
    finally:
        os.close(fd)


class Command(BaseCommand):
    help = "Report whether this host offers the KVM API that Dezk microVMs need."

    def add_arguments(self, parser):
        parser.add_argument(
            "--require",
            action="store_true",
            help="Exit unsuccessfully when KVM or a supported monitor is unavailable.",
        )

    def handle(self, *args, **options):
        kvm_present = os.path.exists("/dev/kvm")
        kvm_api_version = get_kvm_api_version() if kvm_present else None
        kvm_usable = kvm_api_version == SUPPORTED_KVM_API_VERSION
        monitors = {
            name: shutil.which(name)
            for name in ("firecracker", "cloud-hypervisor", "qemu-system-x86_64")
        }
        selected = next((path for path in monitors.values() if path), None)
        ready = kvm_usable and selected is not None

        self.stdout.write(f"kvm_present={str(kvm_present).lower()}")
        self.stdout.write(f"kvm_usable={str(kvm_usable).lower()}")
        self.stdout.write(
            f"kvm_api_version={kvm_api_version if kvm_api_version is not None else 'none'}"
        )
        self.stdout.write(f"microvm_monitor={selected or 'none'}")
        self.stdout.write(f"qualification_ready={str(ready).lower()}")
        if options["require"] and not ready:
            raise CommandError(
                "KVM qualification requires usable /dev/kvm and a supported monitor."
            )
