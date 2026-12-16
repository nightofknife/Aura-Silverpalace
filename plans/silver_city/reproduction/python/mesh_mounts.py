"""Map only the asset mounts used by the PC collision references."""
from pathlib import PurePosixPath


MOUNTS = (
    ('/game/', 'SilverPalace/Content/'),
    ('/engine/basicshapes/', 'Engine/Content/BasicShapes/'),
    ('/pcgtoollibrary/meshes/base/', 'SilverPalace/Plugins/SPEngine/PCGToolLibrary/Content/Meshes/Base/'),
)


def asset_package(asset):
    """Normalize an indexed asset path to the package name used in imports."""
    path = str(asset).replace('\\', '/').casefold()
    if not path.endswith('.uasset') or not _safe(path):
        return None
    for package, prefix in MOUNTS:
        if path.startswith(prefix.casefold()):
            return package + path[len(prefix):-7]
    return None


def dependency_asset(package, *, explicit_mesh=False):
    """Convert an unresolved static mesh package to a case-insensitive search key."""
    package = package.casefold()
    if not package.startswith('/') or not _safe(package[1:]):
        return None
    for mount, prefix in MOUNTS:
        if not package.startswith(mount):
            continue
        stem = PurePosixPath(package).name
        if mount == '/game/' and not explicit_mesh and not (
            stem.startswith(('sm_', 'ph_')) or
            ('/meshes/' in package and not stem.startswith(('m_', 'mi_', 't_', 'mat_')))
        ):
            return None
        return prefix.casefold() + package[len(mount):] + '.uasset'
    return None


def _safe(relative):
    return not set(relative.split('/')).intersection({'', '.', '..'}) and ':' not in relative and '\\' not in relative
