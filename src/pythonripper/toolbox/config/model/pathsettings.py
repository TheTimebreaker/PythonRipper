import platformdirs
from pydantic import Field
from pydantic_gui_settings_editor.types import DirectoryPath

from .shared_model_data import StrictBaseModel


class PathSettings(StrictBaseModel):
    _user_data_path = platformdirs.PlatformDirs("PythonRipper", "TheTimebreaker").user_data_path
    use_es_search: bool = Field(
        default=False,
        title="Use Everything search",
        description=(
            "Will use voidtools 'Everything search' for operations that iterate over files and directories within a given path.\n"
            "This will be significantly faster, if the given path is indexed and if 'Everything search' is correctly installed.\n"
            "If enabled, it will still be checked whether 'Everything search' is working correctly and will fall back to other methods if not."
        ),
    )
    downloads: DirectoryPath = Field(
        default=_user_data_path / "downloads",
        title="Download root directory",
        description=(
            "Choose a root directory, where all recently downloaded files are stored within.\n"
            "Files will be moved to 'storage' when processed (which will do file conversions and duplication checks)."
        ),
    )
    storage: DirectoryPath = Field(
        default=_user_data_path / "storage",
        title="Storage root directory",
        description=(
            "Choose a root directory, where all processed files are stored within.\n"
            "Files will be moved from 'downloads' to this when processed (which will do file conversions and duplication checks).\n"
            "Files can be moved further to 'archive', where files and filehashes can be stored, "
            "so they can still be referenced by duplication checks."
        ),
    )
    archive: DirectoryPath = Field(
        default=_user_data_path / "archive",
        title="Download root directory",
        description=(
            "Choose a root directory, where all archived files and filehashes are stored within.\n"
            "Files will be moved from 'storage' to this when archived, so they can still be referenced by duplication checks."
        ),
    )
    download_history: DirectoryPath = Field(
        default=_user_data_path / "download_history",
        title="Download history directory",
        description="Choose a root directory, where all download history objects are stored.",
    )
    selenium_driver_root: DirectoryPath = Field(
        default=_user_data_path / "selenium_drivers",
        title="Selenium webdriver directory",
        description=(
            "Choose a root directory, where all chromedriver and geckodriver binaries are stored.\n"
            "These binaries are required for easily adding things-to-download to your configuration."
        ),
    )
