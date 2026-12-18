from alasio.codegen.asar import AsarArchive
from alasio.deploy_dev.pack.encode_manifest import PackEncodeManifest
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.ext.path.calc import subpath, to_posix
from alasio.logger import logger


class StaticFiles:
    """
    The files built from the working tree, not committed to git.

    The frontend build (``frontend/build/**``) is published as
    ``deploy_data/frontend/**`` with its manifest, and the webapp build
    (``webapp/dist`` and ``webapp/package.json``) as
    ``deploy_data/webapp/app.asar``. A build output is not a file of the git
    history: the caller merges these files into the build of the commit the
    working tree is checked out at, they are never listed as the files of
    another commit.
    """

    def __init__(self, root, folder='alasio'):
        """
        Args:
            root (str): Project root, the working tree holding the build outputs
            folder (str): Top level folder of the library in the project.
                Defaults to 'alasio'.
        """
        self.root = PathStr.new(root)
        self.folder = folder

    @cached_property
    def files(self):
        """
        The static files of the working tree.

        Returns:
            dict[str, bytes]: {filepath: content}
        """
        out = {}
        root = self.root

        # frontend
        frontend_root = root / 'frontend/build'
        if frontend_root.isdir():
            count = 0
            frontend_manifest = PackEncodeManifest()
            for file in frontend_root.iter_files(recursive=True):
                content = atomic_read_bytes(file)
                path = f'{self.folder}/deploy_data/frontend/{to_posix(subpath(file, frontend_root))}'
                out[path] = content
                frontend_manifest.add_file(path, content)
                count += 1
            logger.info(f'Loaded {count} frontend files')

            # frontend-manifest.pack
            path = f'{self.folder}/deploy_data/frontend-manifest.pack'
            out[path] = b''.join(frontend_manifest.iter_manifest_data())
        elif (root / 'frontend').isdir():
            logger.warning(f'Frontend build not found, the wheel has no frontend: {frontend_root}')

        # webapp
        webapp_root = root / 'webapp'
        if (webapp_root / 'dist').isdir() and (webapp_root / 'package.json').isfile():
            count_webapp = 0
            with AsarArchive() as asar:
                # package.json.main is dist/main/index.js, the archive must
                # keep the dist/ prefix to match electron-builder's layout
                count_webapp += asar.add_folder(webapp_root / 'dist', prefix='dist')
                asar.add_file(webapp_root / 'package.json')
                count_webapp += 1
                asar.write(webapp_root / 'release/app.asar')
            content = atomic_read_bytes(webapp_root / 'release/app.asar')
            path = f'{self.folder}/deploy_data/webapp/app.asar'
            out[path] = content
            logger.info(f'Loaded {count_webapp} webapp files -> 1 webapp files')
        elif webapp_root.isdir():
            logger.warning(f'Webapp build not found, the wheel has no webapp: {webapp_root}')

        return out
