"""Central file read/write functions."""

import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Generator, Iterable
from http.cookiejar import Cookie, MozillaCookieJar
from pathlib import Path
from typing import Any, Literal

import aiofiles
import aiofiles.ospath as aiopath
import aioshutil
import curl_cffi
import imagesize
import pillow_jxl  # noqa: F401
from PIL import Image
from psd_tools import PSDImage
from send2trash import send2trash

import pythonripper.toolbox.centralfunctions as cf
from pythonripper.toolbox.config import ConfigObject, config
from pythonripper.toolbox.config.model import DimensionLimit, FileDeletionMode, Format, alternative_extensions


def match_extension(string: str, before_symbol: str = ".") -> str | None:
    """Matches a lot of known multi-media file extensions and returns if found (without the extension dot)."""
    pattern = (
        "\\"
        + before_symbol
        + r"""(avif|jpg|jpeg|jfif|tiff|tif|webp|webm|gifv|gif|mp4|m4v|pdf|png|txt|swf|bmp|m4a|opus|ogg|mp3|aac|db|csv|bak|zip|psd)"""
    )
    string = string.lower()
    matched = re.search(pattern, string)
    if matched:
        return matched.group(1)
    return None


def iter_filesystem_es(
    input_dir: Path,
    include_subdirs: bool = True,
    return_type: Literal["files", "directories", "both"] = "files",
    allowed_file_extensions: Iterable[str] | None = None,
) -> Generator[Path]:
    logging.info(
        "Using 'Everything search' to iter elements from %s (%s).",
        input_dir,
        "including subdirectories" if include_subdirs else "without subdirectories",
    )

    cli = shutil.which("es") or shutil.which("es.exe")
    if not cli:
        raise RuntimeError

    cmd: list[str] = [
        cli,
        "-cp",
        "65001",  # Force UTF-8 output
        "-full-path",
        "-path",
        str(input_dir),
    ]
    if not include_subdirs:
        input_depth = len(input_dir.parents)
        cmd.append(f"depth:{input_depth+1}")
    if allowed_file_extensions:
        cmd.append(f"ext:{';'.join(allowed_file_extensions)}")

    with subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as proc:
        if not proc.stdout:
            sys.exit(1)
        for line in proc.stdout:
            file_path_str = line.rstrip("\r\n")
            if not file_path_str:
                continue

            file_path: Path = Path(file_path_str)
            if not file_path.exists():
                continue
            if return_type == "files" and not file_path.is_file():
                continue
            elif return_type == "directories" and not file_path.is_dir():
                continue

            yield file_path

        if proc.wait() != 0:
            raise RuntimeError(f"Everything exited with code {proc.returncode}")


def iter_filesystem_walk(
    input_dir: Path,
    include_subdirs: bool = True,
    return_type: Literal["files", "directories", "both"] = "files",
    allowed_file_extensions: Iterable[str] | None = None,
) -> Generator[Path]:
    logging.info(
        "Using 'os.walk' to iter elements from %s (%s).",
        input_dir,
        "including subdirectories" if include_subdirs else "without subdirectories",
    )
    if include_subdirs:
        # As much as I dislike os for this, it is about 10 times faster compared to Path().rglob("*")
        for root, dirs, files in os.walk(input_dir):
            if return_type in ("files", "both"):
                for file in files:
                    p = Path(root) / file
                    if allowed_file_extensions is None or p.suffix in allowed_file_extensions:
                        yield p
            if return_type in ("directories", "both"):
                for dir in dirs:
                    yield Path(root) / dir
    else:
        for p in input_dir.iterdir():
            if return_type in ("files", "both") and p.is_file():
                if allowed_file_extensions is None or p.suffix in allowed_file_extensions:
                    yield p
            if return_type in ("directories", "both") and p.is_dir():
                yield p


def iter_directories(input_dir: Path, include_subdirs: bool = True) -> Generator[Path]:
    everything_installed: bool = bool(shutil.which("es") or shutil.which("es.exe"))
    if everything_installed and config.settings.general.paths.use_es_search:
        return iter_filesystem_es(input_dir=input_dir, include_subdirs=include_subdirs, return_type="directories")
    return iter_filesystem_walk(input_dir=input_dir, include_subdirs=include_subdirs, return_type="directories")


def iter_files(input_dir: Path, include_subdirs: bool = True, allowed_file_extensions: Iterable[str] | None = None) -> Generator[Path]:
    """Generator for all files in a given directory (optionally including subdirs)"""
    everything_installed: bool = bool(shutil.which("es") or shutil.which("es.exe"))
    if everything_installed and config.settings.general.paths.use_es_search:
        return iter_filesystem_es(
            input_dir=input_dir, include_subdirs=include_subdirs, return_type="files", allowed_file_extensions=allowed_file_extensions
        )
    return iter_filesystem_walk(
        input_dir=input_dir, include_subdirs=include_subdirs, return_type="files", allowed_file_extensions=allowed_file_extensions
    )


def list_directories(input_dir: Path, include_subdirs: bool = True) -> list[Path]:
    return [x for x in iter_directories(input_dir, include_subdirs)]


def list_files(input_dir: Path, include_subdirs: bool = True, allowed_file_extensions: Iterable[str] | None = None) -> list[Path]:
    """Returns list (fullpath) of all files in a given directory"""
    return [x for x in iter_files(input_dir, include_subdirs, allowed_file_extensions=allowed_file_extensions)]


def is_dir_empty(directory: Path) -> bool:
    """Checks whether a folder path leads to an empty folder."""
    if directory.is_dir():
        return not any(directory.iterdir())
    return False


def verify_filename(filename: str, replace_by: str = "_") -> str:
    """Returns verified version of input filename (replaces chars, that cause problems in Windows, Linux and MacOS)"""

    # Replaces illegal characters (or at least all chars, that may cause problems, but aren't absolutely impossible)
    illegal_characters_linux = ["/"]
    illegal_characters_windows = ["<", ">", ":", '"', "/", "\\", "|", "?", "*", "\n", "\t"]
    illegal_characters_macos = [":", "/"]
    for char in illegal_characters_linux + illegal_characters_macos + illegal_characters_windows:
        filename = filename.replace(char, replace_by)

    # If the filename ends with a dot or space, this may cause problems in Windows
    while filename[-1] in (".", " "):
        filename = filename[0:-1]
    while filename[0] == " ":
        filename = filename[1:]
    while ".." in filename:
        filename = filename.replace("..", "_.")

    # Double file extensions
    for extension, mapped in alternative_extensions.items():
        if filename.endswith(extension):
            filename = filename.replace(extension, mapped)

    other_map = {"%2C": ","}
    for what, by in other_map.items():
        filename = filename.replace(what, by)

    return filename


def backup_file(file: Path) -> None:
    filebak = file.with_name(file.name + ".bak")
    if file.is_file():
        if "win32" in sys.platform:
            if filebak:
                try:
                    subprocess.check_call(["attrib", "-H", str(filebak)])  # makes bak file unhidden so shutil can work
                except FileNotFoundError:
                    pass
            shutil.copy(file, filebak)
        elif "linux" in sys.platform:
            shutil.copy(file, filebak)
        else:
            raise Exception(f"Cant progress, system: {sys.platform} not implemented")


async def atomic_write(
    filepath: Path, data: str | bytes | dict[Any, Any], encoding: str | None = "utf-8", newline: str | None = None, append: bool = False
) -> None:
    """Write data to a file atomically, creating a .bak backup if the file exists."""
    if await aiopath.isdir(filepath):
        raise ValueError("Cannot write file contents to a directory.")

    # Backup
    if await aiopath.isfile(filepath):
        backup_path = filepath.with_suffix(filepath.suffix + ".bak")
        if await aiopath.isfile(backup_path):
            try:
                await asyncio.to_thread(backup_path.unlink)
            except PermissionError:
                await asyncio.to_thread(subprocess.run, ["attrib", "-H", str(backup_path.resolve())], check=True)
                await asyncio.to_thread(backup_path.unlink)
        await aioshutil.copy2(filepath, backup_path)

    # Actual writing process
    if append is True:
        tmp_path = filepath.with_suffix(filepath.suffix + ".tmp")
        try:
            await aioshutil.copy2(filepath, tmp_path)
        except FileNotFoundError:
            pass

        if isinstance(data, str):
            write_type = "a"
        elif isinstance(data, bytes):
            write_type = "ab"
            encoding = None
            newline = None
        elif isinstance(data, dict):
            write_type = "a"
            data = json.dumps(data, indent=4, ensure_ascii=False)
        else:
            raise TypeError("Tried to write invalid data to %s.", filepath)

        async with aiofiles.open(tmp_path, mode=write_type, encoding=encoding, newline=newline) as file:  # type: ignore
            file: aiofiles.threadpool.binary.AsyncBufferedReader  # type: ignore
            await file.write(data)

    else:
        if isinstance(data, str):
            write_type = "w"
        elif isinstance(data, bytes):
            write_type = "wb"
            encoding = None
            newline = None
        elif isinstance(data, dict):
            write_type = "w"
            data = json.dumps(data, indent=4, ensure_ascii=False)
        async with aiofiles.tempfile.NamedTemporaryFile(
            write_type, encoding=encoding, dir=filepath.parent, delete=False, newline=newline
        ) as tmp_file:  # type: ignore
            tmp_file: aiofiles.threadpool.binary.AsyncBufferedReader  # type: ignore
            await tmp_file.write(data)
            tmp_path = Path(tmp_file.name)

    try:
        await asyncio.to_thread(tmp_path.replace, filepath)
    except Exception:
        if await aiopath.isfile(tmp_path):
            await asyncio.to_thread(tmp_path.unlink)


async def download_file(
    config: ConfigObject,
    url: str | None = None,
    headers: dict[str, str] | None = None,
    cookies: list[dict[str, str]] | MozillaCookieJar | None = None,
    path: Path | None = None,
    filename: str = cf.id_generator(20),
    force_overwrite: bool = False,
    request_content: bytes | None = None,
    no_impersonation: bool = False,
) -> bool:  # Return True/False, depending on whether request was successful or not
    """Function, that downloads FILENAME to PATH/FILENAME found at URL using HEADERS/COOKIES in it's HTML request. Returns bool for success/failure"""
    if config is None:
        raise ValueError
    if headers is None:
        headers = {}
    if path is None:
        path = config.paths.test_dir()
    path.mkdir(exist_ok=True, parents=True)
    if filename.endswith("None"):
        raise TypeError("Filename parameter in download was None, this is almost certainly a bug and not intended.")
    filename = verify_filename(filename)
    path_to_filename = path / filename

    if path_to_filename.suffix in config.settings.general.exclusions.unwanted_file_extensions:
        logging.info("[DOWNLOAD FILE] - File skipped, because it is an unwanted file type according to config.")
        return True

    config_allows_overwrites = config and config.settings.general.overwrite_existing_files
    file_exists = await aiopath.isfile(path_to_filename)
    last_error = ""
    if force_overwrite or config_allows_overwrites or not file_exists:
        logging.debug(url)
        for i in range(5, 60, 5):
            if request_content:
                await atomic_write(path_to_filename, request_content)
                logging.debug("Download of file url %s successful.", url)
                return True
            elif url:
                try:
                    logging.info("[DOWNLOAD_FILE] - no_impersonation flag set to: %s", no_impersonation)
                    logging.info("[DOWNLOAD_FILE] - Impersonate: %s", None if no_impersonation else "chrome142")
                    async with curl_cffi.requests.AsyncSession(impersonate=None if no_impersonation else "chrome142", headers=headers) as session:
                        if cookies:
                            for cookie in cookies:
                                if isinstance(cookie, Cookie):
                                    session.cookies.set(
                                        cookie.name,
                                        cookie.value,
                                        domain=cookie.domain,
                                        path=cookie.path,
                                    )
                                else:
                                    session.cookies.set(**cookie)
                        res = await session.get(url, timeout=cf.asynctimeoutseconds(), allow_redirects=True, http_version=1)
                except curl_cffi.requests.exceptions.Timeout:
                    await asyncio.sleep(i)
                    last_error = "curl_cffi.requests.exceptions.Timeout"
                    continue
                except curl_cffi.requests.exceptions.IncompleteRead:
                    last_error = f"download_file encountered an IncompleteRead (response was shorter than announced). Download cancelled. Url: {url}"
                    logging.error(last_error)
                    return False
                except curl_cffi.requests.exceptions.ConnectionError:
                    last_error = f"ConnectionError when downloading url {url} ..."
                    logging.warning(last_error)
                    return False

                if res.status_code == 429:
                    last_error = f"download_file encountered a {res.status_code}. Timeouting. Url: {url}"
                    logging.warning(last_error)
                    await asyncio.sleep(i)
                    continue
                elif res.status_code in (403, 404):  # these codes are important enough for an ERROR msg
                    last_error = f"download_file encountered a {res.status_code}. Cancelling. Url: {url}"
                    logging.error(last_error)
                    return False
                elif res.status_code > 400:  # Immediately stop when encountering a BIG problem
                    last_error = f"download_file encountered a {res.status_code}. Cancelled. Url: {url}"
                    logging.error(last_error)
                    return False
                elif res.status_code == 200:
                    if str(res.headers.get("Content-Type", "")).lower().startswith("text/html"):
                        last_error = f"download_file got a non image content header: {str(res.headers.get("Content-Type", "")).lower()} . Url: {url}"
                        logging.error(last_error)
                        return False
                    await atomic_write(path_to_filename, res.content)
                    logging.debug("Download of file url %s successful.", url)
                    return True

                else:
                    logging.debug(res.status_code)
                    await asyncio.sleep(i)
            else:
                raise TypeError(f'No "requestContent" was given, but bool(url) "{url=}" is not True.')
        logging.error(
            "Download of file url %s failed. Retried multiple times, but never got a valid response. The last detected issued was: %s",
            url,
            last_error,
        )
        return False
    return True


async def image_converter_async(
    file: Path,
    goal_format: str,
    delete_source: bool = False,
    file_deletion_mode: FileDeletionMode = FileDeletionMode.RECYCLEBIN,
    quality_setting: int = 85,
    dimension_limiter: DimensionLimit = DimensionLimit.LIMIT_SHORTER_SIDE,
    dimension_limiter_value: int = 65535,
) -> None:
    Image.MAX_IMAGE_PIXELS = None
    return await asyncio.to_thread(
        image_converter_sync,
        file=file,
        goal_format=goal_format,
        delete_source=delete_source,
        file_deletion_mode=file_deletion_mode,
        quality_setting=quality_setting,
        dimension_limiter=dimension_limiter,
        dimension_limiter_value=dimension_limiter_value,
    )


def image_converter_sync(
    file: Path,
    goal_format: str,
    delete_source: bool,
    file_deletion_mode: FileDeletionMode,
    quality_setting: int,
    dimension_limiter: DimensionLimit,
    dimension_limiter_value: int = 65535,
) -> None:
    Image.MAX_IMAGE_PIXELS = None

    def resize_if_needed(img: Image.Image) -> Image.Image:
        width, height = img.size
        shortest_side = min(width, height)
        longest_side = max(width, height)

        if dimension_limiter == DimensionLimit.LIMIT_HEIGHT:
            scale = dimension_limiter_value / height
        elif dimension_limiter == DimensionLimit.LIMIT_WIDTH:
            scale = dimension_limiter_value / width
        elif dimension_limiter == DimensionLimit.LIMIT_LONGER_SIDE:
            scale = dimension_limiter_value / longest_side
        elif dimension_limiter == DimensionLimit.LIMIT_SHORTER_SIDE:
            scale = dimension_limiter_value / shortest_side

        if scale > 1:  # Only downscaling allowed!
            logging.info("Not downscaling %s , because its dimensions are too small.", file)
            return img

        new_width = round(width * scale)
        new_height = round(height * scale)

        logging.info("Downscaling '%s': %sx%s -> %sx%s", file, width, height, new_width, new_height)

        return img.resize(
            (new_width, new_height),
            Image.Resampling.LANCZOS,
        )

    def funnel(
        img: Image.Image,
    ) -> Path:
        logging.debug("Pipe format: %s", img.format)
        logging.debug("Pipe mode: %s", img.mode)
        logging.debug("Pipe size: %s", img.size)

        file_converted = file.with_name(f"{file.stem}{goal_format}")
        if file_converted.is_file():
            if file == file_converted and delete_source:
                pass
            else:
                file_converted = file_converted.with_name(f"{file.stem}-{cf.id_generator()}.{goal_format}")

        img = resize_if_needed(img)

        if goal_format == Format.PNG:
            img.save(file_converted)
        elif goal_format == Format.JPEG:
            img = img.convert("RGB")
            img.save(file_converted, quality=quality_setting)
        elif goal_format == Format.JPEGXL:
            if img.mode == "P":  # palette not supported in JXL
                logging.debug("Changed image mode to RGB because of an unsupported color profile in the original.")
                img = img.convert("RGB")

            try:
                if file_suffix == Format.JPEG:
                    lossless_container_swaps = config.settings.general.image_conversion_settings.lossless_container_swaps
                    img.save(file_converted, quality=quality_setting, allow_jpeg_reconstruction=False, lossless_jpeg=lossless_container_swaps)
                else:
                    img.save(file_converted, quality=quality_setting)
            except RuntimeError:
                pass

        else:
            raise NotImplementedError("This code branch should be impossible to reach!")
        return file_converted

    def swap_alt_extensions(original_extension: str) -> str:
        for extension, mapped in alternative_extensions.items():
            if original_extension == extension:
                return mapped
        return original_extension

    def is_conversion_needed() -> bool:
        if not file_is_goalformat:
            return True
        if dimension_limiter == DimensionLimit.UNLIMITED:
            return False

        width, height = imagesize.get(file)
        if dimension_limiter == DimensionLimit.LIMIT_HEIGHT:
            return bool(height > dimension_limiter_value)
        elif dimension_limiter == DimensionLimit.LIMIT_WIDTH:
            return bool(width > dimension_limiter_value)
        elif dimension_limiter == DimensionLimit.LIMIT_LONGER_SIDE:
            return bool(max(width, height) > dimension_limiter_value)
        elif dimension_limiter == DimensionLimit.LIMIT_SHORTER_SIDE:
            return bool(min(width, height) > dimension_limiter_value)
        else:
            return False

    supported_formats = {Format.PNG, Format.JPEG, Format.JPEGXL, Format.BMP, Format.WEBP, Format.TIFF, Format.GIF, Format.PSD}
    file_suffix = swap_alt_extensions(file.suffix.lower())
    goal_format = swap_alt_extensions(goal_format)
    file_is_goalformat = file_suffix == goal_format

    if file_suffix not in supported_formats:
        logging.warning("No image conversion supported for %s files. Skipping file %s", file_suffix, file)
        return

    try:
        conversion = is_conversion_needed()
        logging.info("File: %s, Conversion needed: %s", file, conversion)
        if not conversion:
            return

        new_file: Path
        if file_suffix == Format.PSD:
            psd = PSDImage.open(file)
            new_file = funnel(psd.composite())
        elif file_suffix in supported_formats:
            with Image.open(file) as img:
                new_file = funnel(img)
        else:
            raise NotImplementedError("This code branch should be impossible to reach!")

        if file == new_file:
            return
        elif delete_source and file_deletion_mode == FileDeletionMode.RECYCLEBIN:
            send2trash(file)
        elif delete_source and file_deletion_mode == FileDeletionMode.PERMANENT:
            file.unlink(missing_ok=True)

    except Exception as error:
        logging.error("%s: '%s'", type(error).__name__, file)


async def download_text(config: ConfigObject, directory: Path, filename: str, content: str, encoding: str = "utf-8") -> bool:
    filename = verify_filename(filename)
    path_to_filename = directory / filename
    if path_to_filename.suffix in config.settings.general.exclusions.unwanted_file_extensions:
        logging.info("[DOWNLOAD TEXT] - File skipped, because it is an unwanted file type according to config.")
        return True
    if not config.settings.general.overwrite_existing_files and await aiopath.isfile(path_to_filename):  # Skips, if file already exists
        return True
    await atomic_write(path_to_filename, content, encoding=encoding)
    return True


async def download_link(config: ConfigObject, url: str, link_path: Path | None = None) -> Literal[True]:
    if link_path is None:
        link_path = config.paths.linkspath()
    await atomic_write(filepath=link_path, data=url, encoding="utf-8", append=True)
    return True


async def write_update_file(
    data: list[Any],
    dpath: Path,
    previous_ids: list[Any] | None = None,
    key: str | int | None = None,
    bottom_line: dict[Any, Any] | Literal[False] = False,
) -> None:
    """Writes an update file, appending previous update IDs if necessary.

    Assumes that the first entry in "data" is the newest."""
    if previous_ids is None:
        previous_ids = []
    if len(data) > 0:
        current_ids = []
        if len(data) > 10:
            counter = 10
        else:
            counter = len(data)
        if key is None:
            for i in range(counter):
                current_ids.append(data[i])
        else:
            for i in range(counter):
                current_ids.append(str(data[i][key]))
        current_ids = current_ids + previous_ids[0 : 10 - len(current_ids)]  # Table, containing the ten last downloaded IDs

        curr = ";".join(str(x) for x in current_ids)
        prev = ";".join(str(x) for x in previous_ids)
        write_table = [
            curr,
            f"# Previous ID: {prev}",
            "# This file got automatically generated by PythonRipper.",
            "# It got generated as a result of the 'update a local copy' setting.",
            "# The post ID of the post at the very top of whichever list downloaded gets saved and updating downloads will stop, once they reach this file.",  # noqa: E501
            "# Keep in mind, that this updating will only work properly in chronologically ordered lists (/new).",
            "# MODIFY AT YOUR OWN RISK!",
        ]
        if bottom_line:
            key = next(iter(bottom_line.keys()))
            value = bottom_line[key]
            s = f"{key}: {value}"
            write_table.append(s)

        content = "\n".join(write_table)
        filepath = dpath / ".pythonripper"
        await atomic_write(filepath, content)


async def read_update_file(dpath: Path, bottom_line: bool = False) -> list[str] | tuple[list[str], str]:
    pythonripper_file_path = dpath / ".pythonripper"
    pythonripper_file_path_bak = dpath / ".pythonripper.bak"
    try:
        async with aiofiles.open(pythonripper_file_path) as f:
            content = await f.read()
            content_lines = content.splitlines()
            update_ids = content_lines[0].split(";")
            if bottom_line:
                bottom_line_content = content_lines[-1].split(": ")[-1]
                return update_ids, bottom_line_content
            return update_ids
    except FileNotFoundError:
        try:
            async with aiofiles.open(pythonripper_file_path_bak) as f:
                content = await f.read()
                content_lines = content.splitlines()
                update_ids = content_lines[0].split(";")
                if bottom_line:
                    bottom_line_content = content_lines[-1].split(": ")[-1]
                    return update_ids, bottom_line_content
                return update_ids
        except FileNotFoundError:
            pass
    return []


class SqlDownloadHistory:
    def __init__(self, name: str, config: ConfigObject, id_type: Literal["int", "str"] = "int") -> None:
        self.name = name
        self.path = config.paths.downloadhistory() / f"{self.name.lower()}_downloadhistory.db"
        self.conn = sqlite3.connect(self.path)
        if id_type == "int":
            type_str = "INTEGER"
        elif id_type == "str":
            type_str = "STRING"
        self.conn.execute(f"CREATE TABLE IF NOT EXISTS downloads (id {type_str} PRIMARY KEY)")
        self.conn.commit()

    def add(self, file_id: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO downloads (id) VALUES (?)", (str(file_id),))
        self.conn.commit()

    def batch_add(self, file_ids: list[str]) -> None:
        for file_id in file_ids:
            self.conn.execute("INSERT OR IGNORE INTO downloads (id) VALUES (?)", (str(file_id),))
        self.conn.commit()

    def contains(self, file_id: str) -> bool:
        cur = self.conn.execute("SELECT 1 FROM downloads WHERE id=?", (str(file_id),))
        return cur.fetchone() is not None

    def remove(self, file_id: str) -> None:
        self.conn.execute("DELETE FROM downloads WHERE id=?", (str(file_id),))
