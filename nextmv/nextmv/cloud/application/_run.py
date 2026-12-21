"""
Application mixin for managing app runs.
"""

import io
import os
import pathlib
import shutil
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import rich

from nextmv._serialization import deflated_serialize_json
from nextmv.base_model import BaseModel
from nextmv.cloud._archive import package_directory, remove_package, safe_extract
from nextmv.cloud.assets import RunAsset
from nextmv.cloud.client import get_size
from nextmv.cloud.input_set import ManagedInput
from nextmv.cloud.url import DownloadURL
from nextmv.content_format import ContentFormat
from nextmv.deprecated import deprecated
from nextmv.input import Input, InputFormat
from nextmv.logger import log
from nextmv.options import Options
from nextmv.output import ASSETS_KEY, METRICS_KEY, STATISTICS_KEY, Asset, Output, Statistics
from nextmv.polling import DEFAULT_POLLING_OPTIONS, PollingOptions, poll
from nextmv.run import (
    ComparisonValues,
    ExternalRunResult,
    Metadata,
    Run,
    RunComparison,
    RunConfiguration,
    RunInformation,
    RunLog,
    RunOptions,
    RunQueuing,
    RunResult,
    RunTrackingMetadata,
    RunType,
    TimestampedRunLog,
    TrackedRun,
)
from nextmv.status import StatusV2

# Maximum size of the run input/output in bytes. This constant defines the
# maximum allowed size for run inputs and outputs. When the size exceeds this
# value, the system will automatically use the large input upload and/or large
# result download endpoints.
_MAX_RUN_SIZE: int = 5 * 1024 * 1024

if TYPE_CHECKING:
    from . import Application


class ApplicationRunMixin:
    """
    Mixin class for managing app runs within an application.
    """

    def delete_run(self: "Application", run_id: str) -> None:
        """
        Delete a run.

        Parameters
        ----------
        run_id : str
            ID of the run to delete.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> app.delete_run("run-456")
        """

        _ = self.client.request(
            method="DELETE",
            endpoint=f"{self.endpoint}/runs/{run_id}",
        )

    def cancel_run(self: "Application", run_id: str) -> None:
        """
        Cancel a run.

        Parameters
        ----------
        run_id : str
            ID of the run to cancel.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> app.cancel_run("run-456")
        """

        _ = self.client.request(
            method="PATCH",
            endpoint=f"{self.endpoint}/runs/{run_id}/cancel",
        )

    def clone_run(
        self: "Application",
        cloned_run_id: str,
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str = None,
        instance_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        upload_id: str | None = None,
        options: Options | dict[str, str] | None = None,
        configuration: RunConfiguration | dict[str, Any] | None = None,
        json_configurations: dict[str, Any] | None = None,
        input_dir_path: str | None = None,
        managed_input_id: str | None = None,
    ) -> str:
        """
        Clone a run, allowing overrides on various parameters.

        This method fetches all the elements of the run identified with
        `cloned_run_id` and creates a new run with the same characteristics.
        Specifying different arguments such as `input`, `instance_id`, and
        more, allows you to override specific attributes of the original
        (cloned) run.

        Returns the `run_id` of the new (submitted) run.

        Parameters
        ----------
        input: Union[Input, dict[str, Any], ManagedInput, BaseModel, str]
            Input to use for the run. This can be a `nextmv.Input` object,
            `dict`, `ManagedInput`, `BaseModel` or `str`.

            If `nextmv.Input` is used, and the `input_format` is
            `nextmv.ContentFormat.JSON`, then the input data is extracted from
            the `.data` property.

            If you want to work with `nextmv.ContentFormat.MULTI_FILE`, you
            should use the `input_dir_path` argument instead. This argument
            takes precedence over the `input`. If `input_dir_path` is
            specified, this function looks for files in that directory and tars
            them, to later be uploaded using the `upload_data` method. If both
            the `input_dir_path` and `input` arguments are provided, the
            `input` is ignored.

            When `input_dir_path` is specified, the `configuration` argument must
            also be provided. More specifically, the
            `RunConfiguration.format.format_input.input_type` parameter
            dictates what kind of input is being submitted to the Nextmv Cloud.
            Make sure that this parameter is specified when working with the
            following input formats:

            - `nextmv.ContentFormat.MULTI_FILE`

            When working with JSON or text data, use the `input` argument
            directly.

            In general, if an input is too large, it will be uploaded with the
            `upload_data` method.
        instance_id: Optional[str]
            ID of the instance to use for the run. If not provided, the default
            instance ID associated to the Class (`default_instance_id`) is
            used.
        name: Optional[str]
            Name of the run.
        description: Optional[str]
            Description of the run.
        upload_id: Optional[str]
            ID to use when running a large input. If the `input` exceeds the
            maximum allowed size, then it is uploaded and the corresponding
            `upload_id` is used.
        options: Optional[Union[Options, dict[str, str]]]
            Options to use for the run. This can be a `nextmv.Options` object
            or a dict. If a dict is used, the keys must be strings and the
            values must be strings as well. If a `nextmv.Options` object is
            used, the options are extracted from the `.to_cloud_dict()` method.
            Note that specifying `options` overrides the `input.options` (if
            the `input` is of type `nextmv.Input`).
        configuration: Optional[Union[RunConfiguration, dict[str, Any]]]
            Configuration to use for the run. This can be a
            `cloud.RunConfiguration` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration.
        json_configurations: Optional[dict[str, Any]]
            Optional configurations for JSON serialization. This is used to
            customize the serialization before data is sent.
        input_dir_path: Optional[str]
            Path to a directory containing input files. If specified, the
            function will package the files in the directory into a tar file
            and upload it as a large input. This is useful for input formats
            like `nextmv.ContentFormat.MULTI_FILE`.
            If both `input` and `input_dir_path` are specified, the `input` is
            ignored, and the files in the directory are used instead.
        managed_input_id: Optional[str]
            The ID of an existing managed input (`nextmv.cloud.ManagedInput`)
            to use as the run's input.

        Returns
        ----------
        str
            ID (`run_id`) of the new run that was submitted (cloned from the
            original).

        Raises
        ----------
        requests.HTTPError
            If the response status code is not 2xx.
        ValueError
            If the `input` is of type `nextmv.Input` and the `.input_format` is
            not `JSON`. If the final `options` are not of type `dict[str,str]`.
        """

        # Get the basic information of the run.
        run_info = self.run_information(run_id=cloned_run_id)
        metadata = run_info.metadata
        content_format = metadata.content_format

        # We wrap the entire operation in a try/finally to clean up the
        # possible dir temp created under `__resolve_clone_input`.
        new_input, new_input_dir_path = None, None
        try:
            new_input, new_input_dir_path = self.__resolve_clone_input(
                content_format=content_format,
                input=input,
                input_dir_path=input_dir_path,
                cloned_run_id=cloned_run_id,
            )
            new_instance_id = instance_id if instance_id else metadata.application_instance_id
            new_name = self.__resolve_clone_name(name=name, run_name=run_info.name, cloned_run_id=cloned_run_id)
            new_description = self.__resolve_clone_description(
                description=description,
                run_description=run_info.description,
                cloned_run_id=cloned_run_id,
            )
            new_options = self.__resolve_clone_options(options=options, metadata_options=metadata.options)
            parsed_config = self.__extract_run_config(
                input=new_input,
                configuration=configuration,
                dir_path=new_input_dir_path,
            )
            new_run_config = self.__resolve_clone_run_config(
                parsed_config=parsed_config,
                metadata=metadata,
                new_input=new_input,
                new_input_dir_path=new_input_dir_path,
            )
            new_managed_input_id = self.__resolve_clone_managed_input_id(
                managed_input_id=managed_input_id,
                tracking=metadata.tracking,
            )
            run_id = self.__new_run(
                input=new_input,
                instance_id=new_instance_id,
                name=new_name,
                description=new_description,
                upload_id=upload_id,
                options=new_options,
                configuration=new_run_config,
                batch_experiment_id=None,
                external_result=None,
                json_configurations=json_configurations,
                input_dir_path=new_input_dir_path,
                managed_input_id=new_managed_input_id,
                cloned_run_id=cloned_run_id,
            )
        finally:
            # Clean up the auto-created temp dir (only when we created it, not
            # when the caller supplied their own input_dir_path).
            if new_input_dir_path and not input_dir_path:
                shutil.rmtree(new_input_dir_path, ignore_errors=True)

        return run_id

    def clone_run_with_result(
        self: "Application",
        cloned_run_id: str,
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str = None,
        instance_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        run_options: Options | dict[str, str] | None = None,
        polling_options: PollingOptions = DEFAULT_POLLING_OPTIONS,
        configuration: RunConfiguration | dict[str, Any] | None = None,
        json_configurations: dict[str, Any] | None = None,
        input_dir_path: str | None = None,
        output_dir_path: str | None = ".",
        managed_input_id: str | None = None,
    ) -> RunResult:
        """
        Clone a run and poll for the result. This is a convenience method that
        combines the `clone_run` and `run_result_with_polling` methods,
        applying polling logic to check when the run succeeded.

        Parameters
        ----------
        input: Union[Input, dict[str, Any], ManagedInput, BaseModel, str]
            Input to use for the run. This can be a `nextmv.Input` object,
            `dict`, `ManagedInput`, `BaseModel` or `str`.

            If `nextmv.Input` is used, and the `input_format` is
            `nextmv.ContentFormat.JSON`, then the input data is extracted from
            the `.data` property.

            If you want to work with `nextmv.ContentFormat.MULTI_FILE`, you
            should use the `input_dir_path` argument instead. This argument
            takes precedence over the `input`. If `input_dir_path` is
            specified, this function looks for files in that directory and tars
            them, to later be uploaded using the `upload_data` method. If both
            the `input_dir_path` and `input` arguments are provided, the
            `input` is ignored.

            When `input_dir_path` is specified, the `configuration` argument must
            also be provided. More specifically, the
            `RunConfiguration.format.format_input.input_type` parameter
            dictates what kind of input is being submitted to the Nextmv Cloud.
            Make sure that this parameter is specified when working with the
            following input formats:

            - `nextmv.ContentFormat.MULTI_FILE`

            When working with JSON or text data, use the `input` argument
            directly.

            In general, if an input is too large, it will be uploaded with the
            `upload_data` method.
        instance_id: Optional[str]
            ID of the instance to use for the run. If not provided, the default
            instance ID associated to the Class (`default_instance_id`) is
            used.
        name: Optional[str]
            Name of the run.
        description: Optional[str]
            Description of the run.
        run_options: Optional[Union[Options, dict[str, str]]]
            Options to use for the run. This can be a `nextmv.Options` object
            or a dict. If a dict is used, the keys must be strings and the
            values must be strings as well. If a `nextmv.Options` object is
            used, the options are extracted from the `.to_cloud_dict()` method.
            Note that specifying `options` overrides the `input.options` (if
            the `input` is of type `nextmv.Input`).
        polling_options: PollingOptions
            Options to use when polling for the run result. This is a
            convenience method that combines the `new_run` and
            `run_result_with_polling` methods, applying polling logic to check
            when the run succeeded.
        configuration: Optional[Union[RunConfiguration, dict[str, Any]]]
            Configuration to use for the run. This can be a
            `cloud.RunConfiguration` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration.
        json_configurations: Optional[dict[str, Any]]
            Optional configurations for JSON serialization. This is used to
            customize the serialization before data is sent.
        input_dir_path: Optional[str]
            Path to a directory containing input files. If specified, the
            function will package the files in the directory into a tar file
            and upload it as a large input. This is useful for input formats
            like `nextmv.ContentFormat.MULTI_FILE`.
            If both `input` and `input_dir_path` are specified, the `input` is
            ignored, and the files in the directory are used instead.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.
        managed_input_id: Optional[str]
            The ID of an existing managed input (`nextmv.cloud.ManagedInput`)
            to use as the run's input.

        Returns
        ----------
        RunResult
            Result of the run.

        Raises
        ----------
        ValueError
            If the `input` is of type `nextmv.Input` and the `.input_format` is
            not `JSON`. If the final `options` are not of type `dict[str,str]`.
        requests.HTTPError
            If the response status code is not 2xx.
        TimeoutError
            If the run does not succeed after the polling strategy is exhausted
            based on time duration.
        RuntimeError
            If the run does not succeed after the polling strategy is exhausted
            based on number of tries.
        """

        run_id = self.clone_run(
            cloned_run_id=cloned_run_id,
            input=input,
            instance_id=instance_id,
            name=name,
            description=description,
            options=run_options,
            configuration=configuration,
            json_configurations=json_configurations,
            input_dir_path=input_dir_path,
            managed_input_id=managed_input_id,
        )

        return self.run_result_with_polling(
            run_id=run_id,
            polling_options=polling_options,
            output_dir_path=output_dir_path,
        )

    def compare_runs(self: "Application", run_ids: Iterable[str]) -> RunComparison:
        """
        Compare multiple runs by their IDs.

        Parameters
        ----------
        run_ids: Iterable[str]
            An iterable of run IDs to compare.

        Returns
        -------
        ComparedRuns
            An object containing the comparison of the runs.

        Raises
        ------
        ValueError
            If the number of provided runs is less than 1 or greater than 20.
        requests.HTTPError
            If any of the responses when fetching run information is not 2xx.
        """

        unique_run_ids = set(run_ids)
        if len(unique_run_ids) != len(run_ids):
            raise ValueError("Duplicate run IDs provided. Please provide unique run IDs for comparison.")

        run_infos = [self.run_information(run_id) for run_id in run_ids]

        compared_metrics = defaultdict(ComparisonValues)
        compared_options = defaultdict(ComparisonValues)
        compared_metadata = defaultdict(ComparisonValues)
        compared_info = defaultdict(ComparisonValues)
        run_ids = []

        for run_info in run_infos:
            run_id = run_info.id
            run_ids.append(run_id)

            # Gather the info and metadata.
            compared_info = _process_information_comparison(run_id, run_info, compared_info)
            metadata = run_info.metadata
            compared_metadata = _process_metadata_comparison(run_id, metadata, compared_metadata)

            # Gather the metrics.
            metrics = metadata.metrics

            if metrics:
                # If metrics come nested, we extract them.
                if len(metrics.keys()) == 1 and list(metrics.keys())[0] == METRICS_KEY:
                    metrics = metadata.metrics[METRICS_KEY]

                for k, v in metrics.items():
                    if isinstance(v, (int, float)):
                        v = round(v, 5)

                    compared_metrics[k].values[run_id] = v

            # Gather the options.
            options = metadata.options
            if options:
                for k, v in options.active_options.items():
                    compared_options[k].values[run_id] = v

        comp = RunComparison(
            run_ids=run_ids,
            information=compared_info,
            metadata=compared_metadata,
            metrics=compared_metrics if compared_metrics else None,
            options=compared_options if compared_options else None,
        )
        comp.determine_differences()

        return comp

    def download_asset_content(
        self: "Application",
        asset: RunAsset,
        destination: str | pathlib.Path | io.BytesIO | None = None,
    ) -> Any | None:
        """
        Downloads an asset's content to a specified destination.

        Parameters
        ----------
        asset : RunAsset
            The asset to be downloaded.
        destination : str | pathlib.Path | io.BytesIO | None
            The destination where the asset will be saved. This can be a file path
            (as a string or pathlib.Path) or an io.BytesIO object. If None, the asset
            content will not be saved to a file, but returned immediately. If the asset
            type is JSON, the content will be returned as a dict.

        Returns
        -------
        Any or None
            If `destination` is None, returns the asset content: for JSON assets, a
            `dict` parsed from the JSON response; for other asset types, the raw
            `bytes` content. If `destination` is provided, the content is written
            to the given destination and the method returns `None`.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> assets = app.list_assets("run-123")
        >>> asset = assets[0]  # Assume we want to download the first asset
        >>> # Download to a file path
        >>> app.download_asset_content(asset, "polygons.geojson")
        >>> # Download to an in-memory bytes buffer
        >>> import io
        >>> buffer = io.BytesIO()
        >>> app.download_asset_content(asset, buffer)
        >>> # Download and get content directly (for JSON assets)
        >>> content = app.download_asset_content(asset)
        >>> print(content)
        {'type': 'FeatureCollection', 'features': [...]}
        """
        # First, get the download_url for the asset.
        download_url_response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{asset.run_id}/assets/{asset.id}",
        ).json()
        download_url = download_url_response["download_url"]
        asset_type = download_url_response.get("type", "json")

        headers = {"Content-Type": "application/json" if asset_type == "json" else "application/octet-stream"}

        # Stream the content to disk when saving to a file, so that large
        # assets are never held in memory as a whole.
        if destination is not None and not isinstance(destination, io.BytesIO):
            self.client.download_from_presigned_url(url=download_url, destination=destination, headers=headers)
            return None

        # Now, download the asset content using the download_url.
        download_response = self.client.request(
            method="GET",
            endpoint=download_url,
            headers=headers,
        )

        # Save the content to the specified destination.
        if destination is None:
            if asset_type == "json":
                return download_response.json()
            return download_response.content

        destination.write(download_response.content)
        return None

    def list_assets(self: "Application", run_id: str) -> list[RunAsset]:
        """
        List the assets of a run.

        Retrieves a list of assets associated with a specific run. This method ONLY
        returns the asset metadata, the content needs to be fetched via the
        `download_asset_content` method.

        Parameters
        ----------
        run_id : str
            ID of the run to list assets for.

        Returns
        -------
        list[RunAsset]
            List of assets associated with the run.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> assets = app.list_assets("run-123")
        >>> for asset in assets:
        ...     print(asset.id, asset.name)
        b459daa6-1c13-48c6-b4c3-a262ea94cd04 clustering_polygons
        a1234567-89ab-cdef-0123-456789abcdef histogram
        """
        response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{run_id}/assets",
        )
        assets_data = response.json().get("items", [])
        for asset_data in assets_data:
            asset_data["run_id"] = run_id

        return [RunAsset.from_dict(asset) for asset in assets_data]

    def list_runs(self: "Application", status: StatusV2 | None = None, no_pagination: bool = False) -> list[Run]:
        """
        List all runs.

        You can use the optional `status` parameter to filter runs by their
        status. Is not provided, all runs are returned. Pagination is enabled
        by default, but you can disable it with the `no_pagination` argument.
        With pagination enabled, this function will make multiple API calls if
        necessary to retrieve all entities.

        Parameters
        ----------
        status : StatusV2 | None
            Optional status to filter runs by.
        no_pagination : bool, default=False
            Whether to disable pagination when listing runs.

        Returns
        -------
        list[Run]
            List of runs.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.
        """

        runs = []
        func = self.client.request if no_pagination else self.client.request_with_pagination

        kwargs = {
            "method": "GET",
            "endpoint": f"{self.endpoint}/runs",
            "items_key": "runs",
        }
        if no_pagination:
            del kwargs["items_key"]

        response = func(**kwargs)
        response_runs = response.json().get("runs", []) if no_pagination else response

        for resp_run in response_runs or []:
            run = Run.from_dict(resp_run)
            if status is None:
                runs.append(run)
                continue

            if run.status_v2 == status:
                runs.append(run)

        return runs

    def new_run(  # noqa: C901 # Refactor this function at some point.
        self: "Application",
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str = None,
        instance_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        upload_id: str | None = None,
        options: Options | dict[str, str] | None = None,
        configuration: RunConfiguration | dict[str, Any] | None = None,
        batch_experiment_id: str | None = None,
        external_result: ExternalRunResult | dict[str, Any] | None = None,
        json_configurations: dict[str, Any] | None = None,
        input_dir_path: str | None = None,
        managed_input_id: str | None = None,
    ) -> str:
        """
        Submit an input to start a new run of the application. Returns the
        `run_id` of the submitted run.

        Parameters
        ----------
        input: Union[Input, dict[str, Any], ManagedInput, BaseModel, str]
            Input to use for the run. This can be a `nextmv.Input` object,
            `dict`, `ManagedInput`, `BaseModel` or `str`.

            If `nextmv.Input` is used, and the `input_format` is
            `nextmv.ContentFormat.JSON`, then the input data is extracted from
            the `.data` property.

            If you want to work with `nextmv.ContentFormat.MULTI_FILE`, you
            should use the `input_dir_path` argument instead. This argument
            takes precedence over the `input`. If `input_dir_path` is
            specified, this function looks for files in that directory and tars
            them, to later be uploaded using the `upload_data` method. If both
            the `input_dir_path` and `input` arguments are provided, the
            `input` is ignored.

            When `input_dir_path` is specified, the `configuration` argument must
            also be provided. More specifically, the
            `RunConfiguration.format.format_input.input_type` parameter
            dictates what kind of input is being submitted to the Nextmv Cloud.
            Make sure that this parameter is specified when working with the
            following input formats:

            - `nextmv.ContentFormat.MULTI_FILE`

            When working with JSON or text data, use the `input` argument
            directly.

            In general, if an input is too large, it will be uploaded with the
            `upload_data` method.
        instance_id: Optional[str]
            ID of the instance to use for the run. If not provided, the default
            instance ID associated to the Class (`default_instance_id`) is
            used.
        name: Optional[str]
            Name of the run.
        description: Optional[str]
            Description of the run.
        upload_id: Optional[str]
            ID to use when running a large input. If the `input` exceeds the
            maximum allowed size, then it is uploaded and the corresponding
            `upload_id` is used.
        options: Optional[Union[Options, dict[str, str]]]
            Options to use for the run. This can be a `nextmv.Options` object
            or a dict. If a dict is used, the keys must be strings and the
            values must be strings as well. If a `nextmv.Options` object is
            used, the options are extracted from the `.to_cloud_dict()` method.
            Note that specifying `options` overrides the `input.options` (if
            the `input` is of type `nextmv.Input`).
        configuration: Optional[Union[RunConfiguration, dict[str, Any]]]
            Configuration to use for the run. This can be a
            `cloud.RunConfiguration` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration.
        batch_experiment_id: Optional[str]
            ID of a batch experiment to associate the run with. This is used
            when the run is part of a batch experiment.
        external_result: Optional[Union[ExternalRunResult, dict[str, Any]]]
            External result to use for the run. This can be a
            `nextmv.ExternalRunResult` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration. This is used when the run is an external run. We
            suggest that instead of specifying this parameter, you use the
            `track_run` method of the class.
        json_configurations: Optional[dict[str, Any]]
            Optional configurations for JSON serialization. This is used to
            customize the serialization before data is sent.
        input_dir_path: Optional[str]
            Path to a directory containing input files. If specified, the
            function will package the files in the directory into a tar file
            and upload it as a large input. This is useful for input formats
            like `nextmv.ContentFormat.MULTI_FILE`.
            If both `input` and `input_dir_path` are specified, the `input` is
            ignored, and the files in the directory are used instead.
        managed_input_id: Optional[str]
            The ID of an existing managed input (`nextmv.cloud.ManagedInput`)
            to use as the run's input.

        Returns
        ----------
        str
            ID (`run_id`) of the run that was submitted.

        Raises
        ----------
        requests.HTTPError
            If the response status code is not 2xx.
        ValueError
            If the `input` is of type `nextmv.Input` and the `.input_format` is
            not `JSON`. If the final `options` are not of type `dict[str,str]`.
        """

        # We delegate logic to an auxiliary function to reuse it in the
        # `clone_run` method.
        run_id = self.__new_run(
            input=input,
            instance_id=instance_id,
            name=name,
            description=description,
            upload_id=upload_id,
            options=options,
            configuration=configuration,
            batch_experiment_id=batch_experiment_id,
            external_result=external_result,
            json_configurations=json_configurations,
            input_dir_path=input_dir_path,
            managed_input_id=managed_input_id,
            cloned_run_id=None,
        )

        return run_id

    def new_run_with_result(
        self: "Application",
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str = None,
        instance_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        upload_id: str | None = None,
        run_options: Options | dict[str, str] | None = None,
        polling_options: PollingOptions = DEFAULT_POLLING_OPTIONS,
        configuration: RunConfiguration | dict[str, Any] | None = None,
        batch_experiment_id: str | None = None,
        external_result: ExternalRunResult | dict[str, Any] | None = None,
        json_configurations: dict[str, Any] | None = None,
        input_dir_path: str | None = None,
        output_dir_path: str | None = ".",
        managed_input_id: str | None = None,
    ) -> RunResult:
        """
        Submit an input to start a new run of the application and poll for the
        result. This is a convenience method that combines the `new_run` and
        `run_result_with_polling` methods, applying polling logic to check when
        the run succeeded.

        Parameters
        ----------
        input: Union[Input, dict[str, Any], ManagedInput, BaseModel, str]
            Input to use for the run. This can be a `nextmv.Input` object,
            `dict`, `ManagedInput`, `BaseModel` or `str`.

            If `nextmv.Input` is used, and the `input_format` is
            `nextmv.ContentFormat.JSON`, then the input data is extracted from
            the `.data` property.

            If you want to work with `nextmv.ContentFormat.MULTI_FILE`, you
            should use the `input_dir_path` argument instead. This argument
            takes precedence over the `input`. If `input_dir_path` is
            specified, this function looks for files in that directory and tars
            them, to later be uploaded using the `upload_data` method. If both
            the `input_dir_path` and `input` arguments are provided, the
            `input` is ignored.

            When `input_dir_path` is specified, the `configuration` argument must
            also be provided. More specifically, the
            `RunConfiguration.format.format_input.input_type` parameter
            dictates what kind of input is being submitted to the Nextmv Cloud.
            Make sure that this parameter is specified when working with the
            following input formats:

            - `nextmv.ContentFormat.MULTI_FILE`

            When working with JSON or text data, use the `input` argument
            directly.

            In general, if an input is too large, it will be uploaded with the
            `upload_data` method.
        instance_id: Optional[str]
            ID of the instance to use for the run. If not provided, the default
            instance ID associated to the Class (`default_instance_id`) is
            used.
        name: Optional[str]
            Name of the run.
        description: Optional[str]
            Description of the run.
        upload_id: Optional[str]
            ID to use when running a large input. If the `input` exceeds the
            maximum allowed size, then it is uploaded and the corresponding
            `upload_id` is used.
        run_options: Optional[Union[Options, dict[str, str]]]
            Options to use for the run. This can be a `nextmv.Options` object
            or a dict. If a dict is used, the keys must be strings and the
            values must be strings as well. If a `nextmv.Options` object is
            used, the options are extracted from the `.to_cloud_dict()` method.
            Note that specifying `options` overrides the `input.options` (if
            the `input` is of type `nextmv.Input`).
        polling_options: PollingOptions
            Options to use when polling for the run result. This is a
            convenience method that combines the `new_run` and
            `run_result_with_polling` methods, applying polling logic to check
            when the run succeeded.
        configuration: Optional[Union[RunConfiguration, dict[str, Any]]]
            Configuration to use for the run. This can be a
            `cloud.RunConfiguration` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration.
        batch_experiment_id: Optional[str]
            ID of a batch experiment to associate the run with. This is used
            when the run is part of a batch experiment.
        external_result: Optional[Union[ExternalRunResult, dict[str, Any]]] = None
            External result to use for the run. This can be a
            `cloud.ExternalRunResult` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration. This is used when the run is an external run. We
            suggest that instead of specifying this parameter, you use the
            `track_run_with_result` method of the class.
        json_configurations: Optional[dict[str, Any]]
            Optional configurations for JSON serialization. This is used to
            customize the serialization before data is sent.
        input_dir_path: Optional[str]
            Path to a directory containing input files. If specified, the
            function will package the files in the directory into a tar file
            and upload it as a large input. This is useful for input formats
            like `nextmv.ContentFormat.MULTI_FILE`.
            If both `input` and `input_dir_path` are specified, the `input` is
            ignored, and the files in the directory are used instead.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.
        managed_input_id : Optional[str],
            The ID of an existing managed input (`nextmv.cloud.ManagedInput`) to use as
            the run's input.

        Returns
        ----------
        RunResult
            Result of the run.

        Raises
        ----------
        ValueError
            If the `input` is of type `nextmv.Input` and the `.input_format` is
            not `JSON`. If the final `options` are not of type `dict[str,str]`.
        requests.HTTPError
            If the response status code is not 2xx.
        TimeoutError
            If the run does not succeed after the polling strategy is exhausted
            based on time duration.
        RuntimeError
            If the run does not succeed after the polling strategy is exhausted
            based on number of tries.
        """

        run_id = self.new_run(
            input=input,
            managed_input_id=managed_input_id,
            instance_id=instance_id,
            name=name,
            description=description,
            upload_id=upload_id,
            options=run_options,
            configuration=configuration,
            batch_experiment_id=batch_experiment_id,
            external_result=external_result,
            json_configurations=json_configurations,
            input_dir_path=input_dir_path,
        )

        return self.run_result_with_polling(
            run_id=run_id,
            polling_options=polling_options,
            output_dir_path=output_dir_path,
        )

    def run_information(self: "Application", run_id: str) -> RunInformation:
        """
        Get the information of a run, including metadata.

        Retrieves information about a run without including the run output.
        This is useful when you only need the run's status, metadata and other
        non-output attributes.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve information for.

        Returns
        -------
        RunInformation
            Information of the run, including metadata.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> info = app.run_information("run-123")
        >>> print(info.metadata.status_v2)
        StatusV2.succeeded
        """

        response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{run_id}/metadata",
        )
        info = RunInformation.from_dict(response.json())
        info.console_url = self.__console_url(info.id)

        return info

    def run_input(self: "Application", run_id: str, output_dir_path: str | None = ".") -> dict[str, Any] | None:
        """
        Get the input of a run.

        Retrieves the input data that was used for a specific run. This method
        handles both small and large inputs automatically - if the input size
        exceeds the maximum allowed size, it will fetch the input from a
        download URL. If the content format of the run is `csv-archive` or
        `multi-file`, then the `output_dir_path` parameter must be specified.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve the input for.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON input files will be saved. This
            is required if the input is non-JSON. If the directory does not
            exist, it will be created. Uses the current directory by default.

        Returns
        -------
        dict[str, Any] | None
            Input data of the run as a dictionary. If the input format is
            non-JSON (e.g., csv-archive or multi-file), the method returns None
            after saving the input files to the specified `output_dir_path`.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> input_data = app.run_input("run-123")
        >>> print(input_data)
        {'locations': [...], 'vehicles': [...]}
        """
        run_information = self.run_information(run_id=run_id)

        query_params = None
        large = False
        if (
            run_information.metadata.input_size > _MAX_RUN_SIZE
            or run_information.metadata.format.format_input.input_type
            in {InputFormat.CSV_ARCHIVE, ContentFormat.MULTI_FILE}
        ):
            query_params = {"format": "url"}
            large = True

        response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{run_id}/input",
            query_params=query_params,
        )
        if not large:
            return response.json()

        download_url = DownloadURL.from_dict(response.json())

        # See whether we can return the input directly or need to save to the given
        # directory
        if run_information.metadata.format.format_input.input_type != ContentFormat.JSON:
            if not output_dir_path or output_dir_path == "":
                raise ValueError(
                    "If the input format is not JSON, an output_dir_path must be provided.",
                )

            self.__download_and_extract(url=download_url.url, run_id=run_id, output_dir_path=output_dir_path)

            return

        # JSON input can be returned directly.
        download_response = self.client.request(
            method="GET",
            endpoint=download_url.url,
            headers={"Content-Type": "application/json"},
        )
        return download_response.json()

    def run_metadata(self: "Application", run_id: str) -> RunInformation:
        """
        !!! warning
            `run_metadata` is deprecated, use `run_information` instead.

        Get the metadata of a run.

        Retrieves information about a run without including the run output.
        This is useful when you only need the run's status and metadata.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve metadata for.

        Returns
        -------
        RunInformation
            Metadata of the run (run information without output).

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> metadata = app.run_metadata("run-123")
        >>> print(metadata.metadata.status_v2)
        StatusV2.succeeded
        """

        deprecated(
            name="Application.run_metadata",
            reason="`Application.run_metadata` is deprecated, use `Application.run_information` instead",
        )

        response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{run_id}/metadata",
        )
        info = RunInformation.from_dict(response.json())
        info.console_url = self.__console_url(info.id)

        return info

    def run_logs(self: "Application", run_id: str) -> RunLog:
        """
        Get the logs of a run.

        Parameters
        ----------
        run_id : str
            ID of the run to get logs for.

        Returns
        -------
        RunLog
            Logs of the run.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> logs = app.run_logs("run-123")
        >>> print(logs.stderr)
        'Warning: resource usage exceeded'
        """
        response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{run_id}/logs",
        )

        return RunLog.from_dict(response.json())

    def run_logs_with_polling(
        self: "Application",
        run_id: str,
        verbose: bool = False,
        rich_print: bool = False,
        polling_options: PollingOptions = DEFAULT_POLLING_OPTIONS,
        log_func: Callable[[TimestampedRunLog], None] | None = None,
    ) -> list[TimestampedRunLog]:
        """
        Get the logs of a run with polling.

        Retrieves the logs of a run. This method polls for the logs until the
        run finishes executing or the polling strategy is exhausted. It is the
        "real-time" equivalent of the `run_logs` method. After the polling is
        done, all the logs are returned sorted by timestamp. You can use the
        `verbose` parameter to print the logs as they are obtained during the
        polling process. You can also use the `rich_print` parameter to enable
        rich printing for better formatting of the logs.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve the logs for.
        verbose : bool, default=False
            Whether to print the logs as they are obtained during the polling
            process.
        rich_print : bool, default=False
            Whether to use rich printing for better formatting of the logs.
        polling_options : PollingOptions, default=_DEFAULT_POLLING_OPTIONS
            Options to use when polling for the run logs.
        log_func : Optional[Callable[[TimestampedRunLog], None]], default=None
            Optional custom logging function callback. This function is invoked
            independently of the `verbose` flag. It needs to take a
            `TimestampedRunLog` as its argument and return `None`.

        Returns
        -------
        list[TimestampedRunLog]
            List of timestamped logs of the run.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.
        TimeoutError
            If the run does not complete after the polling strategy is
            exhausted based on time duration.
        RuntimeError
            If the run does not complete after the polling strategy is
            exhausted based on number of tries.

        Examples
        --------
        >>> from nextmv import PollingOptions
        >>> # Create custom polling options
        >>> polling_opts = PollingOptions(max_tries=50, max_duration=600)
        >>> # Get run logs with polling
        >>> logs = app.run_logs_with_polling("run-123", polling_opts)
        >>> for log in logs:
        ...     print(f"[{log.timestamp}] {log.log}")
        [2024-01-01T12:00:00Z] Starting optimization...
        [2024-01-01T12:00:05Z] Found initial solution
        ...
        """

        sleep_duration_hint = 0
        logs = []
        query_params = None

        def polling_func() -> tuple[Any, bool]:
            nonlocal sleep_duration_hint
            nonlocal query_params

            # Perform the actual request to the API.
            response = self.client.request(
                method="GET",
                endpoint=f"{self.endpoint}/runs/{run_id}/logs/live",
                query_params=query_params,
            )
            json_resp = response.json()

            # Get the logs of the current request. Print them if verbose is
            # enabled and append them to the overall logs.
            for resp_log in json_resp.get("items", []):
                log_entry = TimestampedRunLog.from_dict(resp_log)
                if log_func is not None:
                    log_func(log_entry)
                if verbose:
                    msg = f"[{log_entry.timestamp}] {log_entry.log}"
                    if rich_print:
                        rich.print(msg, file=sys.stderr)
                    else:
                        log(msg)

                logs.append(log_entry)

            # We are done asking for logs if the run is in a final state.
            status_v2 = StatusV2(json_resp.get("status_v2", "none"))
            if status_v2 in {
                StatusV2.succeeded,
                StatusV2.failed,
                StatusV2.canceled,
            }:
                return logs, True

            # Store the server's hint for the next sleep duration.
            sleep_duration_hint = json_resp.get("next_available_in_seconds", 0)

            # Update the query parameters for the next request.
            since = json_resp.get("next_page_token")
            if since is not None:
                query_params = {"since": since}

            return logs, False

        def sleep_func() -> float:
            return sleep_duration_hint if sleep_duration_hint > 0 else 0

        polling_options.sleep_duration_func = sleep_func
        logs = poll(polling_options=polling_options, polling_func=polling_func)

        return sorted(logs, key=lambda log: log.timestamp)

    def run_output(self: "Application", run_id: str, output_dir_path: str | None = ".") -> dict[str, Any] | None:
        """
        Gets the output, and only the output, of a run.

        This method is different from the `run_result` method, which retrieves
        the complete result of a run, including the run output. This method is
        useful when you only need the output of a run and not the complete
        result with metadata.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve the output for.

        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.

        Returns
        -------
        dict[str, Any] | None
            Output of the run as a dictionary. If the output format is non-JSON,
            the method returns None after saving the output files to the specified
            `output_dir_path`.
        """

        # Get the run information to check how we need to handle the output.
        run_information = self.run_information(run_id=run_id)

        output, _ = self.__run_output(
            run_id=run_id,
            run_information=run_information,
            output_dir_path=output_dir_path,
        )

        return output

    def __run_output(
        self: "Application",
        run_id: str,
        run_information: RunInformation,
        output_dir_path: str | None = ".",
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """
        Gets the output of a run, given its already fetched information.

        Private counterpart of `run_output`, so callers that already hold the
        run information (such as `__run_result`) do not fetch it again.

        Returns a tuple of the output (as `run_output` returns it) and the
        `/runs/{id}/output?format=url` response (the download URL), which is
        None when no download URL was requested.
        """

        output_format = run_information.metadata.format.format_output.output_type
        is_json = output_format == ContentFormat.JSON

        # We need to specify `output_dir_path` for non-JSON.
        if not is_json and (not output_dir_path or output_dir_path == ""):
            raise ValueError(
                f"Output format is {output_format.value} (not json), an `output_dir_path` must be provided.",
            )

        # If the output is large or non-JSON, we need to fetch it from the
        # download URL.
        query_params = None
        use_presigned_url = False
        if not is_json or run_information.metadata.output_size > _MAX_RUN_SIZE:
            query_params = {"format": "url"}
            use_presigned_url = True

        response = self.client.request(
            method="GET",
            endpoint=f"{self.endpoint}/runs/{run_id}/output",
            query_params=query_params,
        )
        json_resp = response.json()

        # If we don't need to use a presigned URL, we can return the output
        # directly. Only attempt to download the output once the run has
        # reached a final state. This avoids hitting the pre-signed URL for
        # queued or running executions.
        if not use_presigned_url:
            return json_resp, None
        if not run_information.metadata.run_is_finalized():
            return json_resp, None

        download_url = DownloadURL.from_dict(json_resp)

        # If the run is JSON, we can just return the large output immediately.
        if is_json:
            download_response = self.client.request(
                method="GET",
                endpoint=download_url.url,
                headers={"Content-Type": "application/json"},
            )
            return download_response.json(), json_resp

        # At this point, we know that we are working with non-JSON data.
        self.__download_and_extract(url=download_url.url, run_id=run_id, output_dir_path=output_dir_path)

        return None, json_resp

    def run_result(self: "Application", run_id: str, output_dir_path: str | None = ".") -> RunResult:
        """
        Get the result of a run.

        Retrieves the complete result of a run, including the run output.

        Parameters
        ----------
        run_id : str
            ID of the run to get results for.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.

        Returns
        -------
        RunResult
            Result of the run, including output.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Examples
        --------
        >>> result = app.run_result("run-123")
        >>> print(result.metadata.status_v2)
        'succeeded'
        """

        run_information = self.run_information(run_id=run_id)

        return self.__run_result(
            run_id=run_id,
            run_information=run_information,
            output_dir_path=output_dir_path,
        )

    def run_result_with_polling(
        self: "Application",
        run_id: str,
        polling_options: PollingOptions = DEFAULT_POLLING_OPTIONS,
        output_dir_path: str | None = ".",
    ) -> RunResult:
        """
        Get the result of a run with polling.

        Retrieves the result of a run including the run output. This method polls
        for the result until the run finishes executing or the polling strategy
        is exhausted.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve the result for.
        polling_options : PollingOptions, default=_DEFAULT_POLLING_OPTIONS
            Options to use when polling for the run result.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.

        Returns
        -------
        RunResult
            Complete result of the run including output data.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.
        TimeoutError
            If the run does not complete after the polling strategy is
            exhausted based on time duration.
        RuntimeError
            If the run does not complete after the polling strategy is
            exhausted based on number of tries.

        Examples
        --------
        >>> from nextmv import PollingOptions
        >>> # Create custom polling options
        >>> polling_opts = PollingOptions(max_tries=50, max_duration=600)
        >>> # Get run result with polling
        >>> result = app.run_result_with_polling("run-123", polling_opts)
        >>> print(result.output)
        {'solution': {...}}
        """

        def polling_func() -> tuple[Any, bool]:
            run_information = self.run_information(run_id=run_id)
            if run_information.metadata.run_is_finalized():
                return run_information, True

            return None, False

        run_information = poll(polling_options=polling_options, polling_func=polling_func)

        return self.__run_result(
            run_id=run_id,
            run_information=run_information,
            output_dir_path=output_dir_path,
        )

    def track_run(
        self: "Application",
        tracked_run: TrackedRun,
        instance_id: str | None = None,
        configuration: RunConfiguration | dict[str, Any] | None = None,
    ) -> str:
        """
        Track an external run.

        This method allows you to register in Nextmv a run that happened
        elsewhere, as though it were executed in the Nextmv platform. Having
        information about a run in Nextmv is useful for things like
        experimenting and testing.

        Please read the documentation on the `TrackedRun` class carefully, as
        there are important considerations to take into account when using this
        method. For example, if you intend to upload JSON input/output, use the
        `input`/`output` attributes of the `TrackedRun` class. On the other
        hand, if you intend to track files-based input/output, use the
        `input_dir_path`/`output_dir_path` attributes of the `TrackedRun`
        class.

        Parameters
        ----------
        tracked_run : TrackedRun
            The run to track.
        instance_id : Optional[str], default=None
            Optional instance ID if you want to associate your tracked run with
            an instance.
        configuration: Optional[Union[RunConfiguration, dict[str, Any]]]
            Configuration to use for the run. This can be a
            `cloud.RunConfiguration` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration.

        Returns
        -------
        str
            The ID of the run that was tracked.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.
        ValueError
            If the tracked run does not have an input or output.

        Examples
        --------
        >>> from nextmv.cloud import Application
        >>> from nextmv import TrackedRun
        >>> app = Application(id="app_123")
        >>> tracked_run = TrackedRun(input={"data": [...]}, output={"solution": [...]})
        >>> run_id = app.track_run(tracked_run)
        """

        input_upload_id = self.__handle_tracked_run_input(tracked_run)

        # Create the external run result and we add properties to it as required.
        external_result = ExternalRunResult(
            status=tracked_run.status.value,
            execution_duration=tracked_run.duration,
        )

        output_upload_id = self.__handle_tracked_output(tracked_run)
        if output_upload_id is not None:
            external_result.output_upload_id = output_upload_id

        logs_upload_id = self.__handle_tracked_run_logs(tracked_run)
        if logs_upload_id is not None:
            external_result.error_upload_id = logs_upload_id

        if tracked_run.error is not None and tracked_run.error != "":
            external_result.error_message = tracked_run.error

        # Handle the statistics upload if provided.
        stats_upload_id = self.__handle_tracked_run_statistics(tracked_run)
        if stats_upload_id is not None:
            external_result.statistics_upload_id = stats_upload_id

        metrics_upload_id = self.__handle_tracked_run_metrics(tracked_run)
        if metrics_upload_id is not None:
            external_result.metrics_upload_id = metrics_upload_id

        # Handle the assets upload if provided.
        assets_upload_id = self.__handle_tracked_run_assets(tracked_run)
        if assets_upload_id is not None:
            external_result.assets_upload_id = assets_upload_id

        return self.new_run(
            upload_id=input_upload_id,
            external_result=external_result,
            instance_id=instance_id,
            name=tracked_run.name,
            description=tracked_run.description,
            configuration=configuration,
        )

    def track_run_with_result(
        self: "Application",
        tracked_run: TrackedRun,
        polling_options: PollingOptions = DEFAULT_POLLING_OPTIONS,
        instance_id: str | None = None,
        output_dir_path: str | None = ".",
        configuration: RunConfiguration | dict[str, Any] | None = None,
    ) -> RunResult:
        """
        Track an external run and poll for the result. This is a convenience
        method that combines the `track_run` and `run_result_with_polling`
        methods. It applies polling logic to check when the run was
        successfully registered.

        Parameters
        ----------
        tracked_run : TrackedRun
            The run to track.
        polling_options : PollingOptions
            Options to use when polling for the run result.
        instance_id: Optional[str]
            Optional instance ID if you want to associate your tracked run with
            an instance.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.
        configuration: Optional[Union[RunConfiguration, dict[str, Any]]]
            Configuration to use for the run. This can be a
            `cloud.RunConfiguration` object or a dict. If the object is used,
            then the `.to_dict()` method is applied to extract the
            configuration.

        Returns
        -------
        RunResult
            Result of the run.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.
        ValueError
            If the tracked run does not have an input or output.
        TimeoutError
            If the run does not succeed after the polling strategy is
            exhausted based on time duration.
        RuntimeError
            If the run does not succeed after the polling strategy is
            exhausted based on number of tries.
        """
        run_id = self.track_run(
            tracked_run=tracked_run,
            instance_id=instance_id,
            configuration=configuration,
        )

        return self.run_result_with_polling(
            run_id=run_id,
            polling_options=polling_options,
            output_dir_path=output_dir_path,
        )

    def __download_and_extract(self: "Application", url: str, run_id: str, output_dir_path: str) -> None:
        """
        Auxiliary function that streams the `.tar.gz` archive behind a
        presigned download URL to a temporary file and safely extracts its
        contents to `output_dir_path`, which is created if needed.
        """

        os.makedirs(output_dir_path, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmpdirname:
            temp_tar_path = os.path.join(tmpdirname, f"{run_id}.tar.gz")
            self.client.download_from_presigned_url(
                url=url,
                destination=temp_tar_path,
                headers={"Content-Type": "application/json"},
            )
            safe_extract(temp_tar_path, output_dir_path)

    def _package_inputs(self: "Application", dir_path: str) -> str:
        """
        This is an auxiliary function for packaging the inputs found in the
        provided `dir_path`. All the files found in the directory are tarred and
        g-zipped. This function returns the tar file path that contains the
        packaged inputs. The tar file is created in a new temporary directory,
        which the caller should remove with `remove_package` once the tar file
        has been uploaded.

        Raises a `ValueError` if the files exceed the limits for multi-file
        content (number of files, uncompressed and compressed size).
        """

        return package_directory(dir_path)

    def __new_run(  # noqa: C901
        self: "Application",
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str = None,
        instance_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        upload_id: str | None = None,
        options: Options | dict[str, str] | None = None,
        configuration: RunConfiguration | dict[str, Any] | None = None,
        batch_experiment_id: str | None = None,
        external_result: ExternalRunResult | dict[str, Any] | None = None,
        json_configurations: dict[str, Any] | None = None,
        input_dir_path: str | None = None,
        managed_input_id: str | None = None,
        cloned_run_id: str | None = None,
    ) -> str:
        """
        Auxiliary method to start a new run.
        """

        input_dir_used = input_dir_path is not None and input_dir_path != ""
        if input_dir_used:
            if not os.path.exists(input_dir_path):
                raise ValueError(f"Directory {input_dir_path} does not exist.")

            if not os.path.isdir(input_dir_path):
                raise ValueError(f"Path {input_dir_path} is not a directory.")

        input_data = self.__extract_input_data(input)

        managed_input_used, managed_input = self.__prepare_managed_input(
            managed_input=input,
            managed_input_id=managed_input_id,
        )
        if managed_input_used:
            input = managed_input
            if input_dir_path is not None and input_dir_path != "":
                raise ValueError("Cannot specify both a managed input and an input directory path.")

        input_size = 0
        if input_data is not None:
            input_size = get_size(input_data)

        upload_id_used = upload_id is not None and upload_id != ""
        if self.__upload_url_required(
            uploaded_input_used=upload_id_used or managed_input_used,
            input_size=input_size,
            input_dir_used=input_dir_used,
            input=input,
        ):
            if input_dir_used:
                # Package first, so that limits are checked before any request.
                tar_file = self._package_inputs(input_dir_path)
                try:
                    upload_url = self.upload_url()
                    self.upload_data(data=input_data, upload_url=upload_url, tar_file=tar_file)
                finally:
                    remove_package(tar_file)
            else:
                upload_url = self.upload_url()
                self.upload_data(data=input_data, upload_url=upload_url)
            upload_id = upload_url.upload_id
            upload_id_used = True

        options_dict = self.__extract_options_dict(options, json_configurations)

        # Builds the payload progressively based on the different arguments
        # that must be provided.
        payload = {}

        # Request payload parameters `input_id`, `upload_id`, and `input`
        # are mutually exclusive. The request will fail if more than one is defined.
        # We prioritize the use of a managed input via `input_id` if defined,
        # use `upload_id` if no managed input is defined but `upload_id` is or
        # the input used necessitated the input be uploaded, and use `input`
        # for all remaining cases.
        if managed_input_used:
            payload["input_id"] = managed_input.id
        elif upload_id_used:
            payload["upload_id"] = upload_id
        else:
            payload["input"] = input_data

        if name is not None:
            payload["name"] = name
        if description is not None:
            payload["description"] = description
        if len(options_dict) > 0:
            for k, v in options_dict.items():
                if not isinstance(v, str):
                    raise ValueError(f"options must be dict[str,str], option {k} has type {type(v)} instead.")
            payload["options"] = options_dict

        resolved_run_config = self.__extract_run_config(input, configuration, input_dir_path)
        payload["configuration"] = resolved_run_config.to_dict()

        if batch_experiment_id is not None:
            payload["batch_experiment_id"] = batch_experiment_id
        if external_result is not None:
            external_dict = (
                external_result.to_dict() if isinstance(external_result, ExternalRunResult) else external_result
            )
            payload["result"] = external_dict

        if cloned_run_id:
            payload["tracking"] = {
                "cloned_run_id": cloned_run_id,
            }

        query_params = {}
        # Instance ID should be empty for ensemble runs.
        effective_instance_id = instance_id or self.default_instance_id
        if effective_instance_id and not resolved_run_config.is_ensemble():
            query_params["instance_id"] = effective_instance_id

        response = self.client.request(
            method="POST",
            endpoint=f"{self.endpoint}/runs",
            payload=payload,
            query_params=query_params,
            json_configurations=json_configurations,
        )

        return response.json()["run_id"]

    def __run_result(
        self: "Application",
        run_id: str,
        run_information: RunInformation,
        output_dir_path: str | None = ".",
    ) -> RunResult:
        """
        Get the result of a run.

        This is a private method that retrieves the complete result of a run,
        including the output data. It handles both small and large outputs,
        automatically using the appropriate API endpoints based on the output
        size. This method serves as the base implementation for retrieving
        run results, regardless of polling strategy.

        Parameters
        ----------
        run_id : str
            ID of the run to retrieve the result for.
        run_information : RunInformation
            Information about the run, including metadata such as output size.
        output_dir_path : Optional[str], default="."
            Path to a directory where non-JSON output files will be saved. This is
            required if the output is non-JSON. If the directory does not exist, it
            will be created. Uses the current directory by default.

        Returns
        -------
        RunResult
            Result of the run, including all metadata and output data.
            For large outputs, the method will fetch the output from
            a download URL.

        Raises
        ------
        requests.HTTPError
            If the response status code is not 2xx.

        Notes
        -----
        This method automatically handles large outputs by checking if the
        output size exceeds _MAX_RUN_SIZE. If it does, the method will request
        a download URL and fetch the output data separately.
        """

        query_params = None
        use_presigned_url = False
        if (
            run_information.metadata.format.format_output.output_type != ContentFormat.JSON
            or run_information.metadata.output_size > _MAX_RUN_SIZE
        ):
            query_params = {"format": "url"}
            use_presigned_url = True

        skip_run_request = use_presigned_url and run_information.metadata.status_v2 == StatusV2.succeeded
        if skip_run_request:
            # For a succeeded run, `GET /runs/{id}?format=url` returns nothing
            # beyond the run information we already have, except for the
            # output URL, which `__run_output` fetches below. Skipping the call
            # matters for large outputs: its response time grows with the output
            # size, and from about 1 GiB it exceeds the API gateway timeout
            # (HTTP 500), while `/runs/{id}/output?format=url` stays fast.
            result = RunResult.from_dict(run_information.to_dict())
        else:
            # Other runs need this call, e.g. for the error log of failed runs.
            response = self.client.request(
                method="GET",
                endpoint=f"{self.endpoint}/runs/{run_id}",
                query_params=query_params,
            )
            result = RunResult.from_dict(response.json())
        result.console_url = self.__console_url(result.id)

        if result.metadata.run_type.run_type == RunType.ENSEMBLE:
            ensemble_response = self.client.request(
                method="GET",
                endpoint=f"{self.endpoint}/runs/{run_id}/ensemble",
            )
            ensemble_result = ensemble_response.json()
            result.ensemble = ensemble_result

        # If we don't need to use a presigned URL, we can return the output
        # directly. Only attempt to download the output once the run has
        # reached a final state. This avoids hitting the `/runs/{id}/output`
        # endpoint for queued or running executions.
        if not use_presigned_url or not run_information.metadata.run_is_finalized():
            return result

        output, download_url = self.__run_output(
            run_id=run_id,
            run_information=run_information,
            output_dir_path=output_dir_path,
        )
        if output is not None:
            result.output = output
        elif skip_run_request:
            # Non-JSON output is saved to `output_dir_path`. As before (when it
            # came from `GET /runs/{id}?format=url`), the result carries the
            # download URL as its output.
            result.output = download_url

        return result

    def __console_url(self: "Application", run_id: str) -> str:
        """Auxiliary method to get the console URL for a run."""

        return f"{self.client.console_url}/app/{self.id}/run/{run_id}?view=details"

    def __upload_url_required(
        self: "Application",
        uploaded_input_used: bool,
        input_size: int,
        input_dir_used: bool,
        input: Input | dict[str, Any] | BaseModel | str = None,
    ) -> bool:
        """
        Auxiliary function to determine if an upload URL is required
        based on the input size, type, and configuration.
        """

        if uploaded_input_used:
            return False

        non_json_payload = False
        if isinstance(input, str):
            non_json_payload = True
        elif isinstance(input, Input) and input.input_format != ContentFormat.JSON:
            non_json_payload = True
        elif input_dir_used:
            non_json_payload = True

        size_exceeds = input_size > _MAX_RUN_SIZE

        return size_exceeds or non_json_payload

    def __extract_input_data(
        self: "Application",
        input: Input | dict[str, Any] | BaseModel | str = None,
    ) -> dict[str, Any] | str | None:
        """
        Auxiliary function to extract the input data from the input, based on
        its type.
        """

        input_data = None
        if isinstance(input, BaseModel):
            input_data = input.to_dict()
        elif isinstance(input, dict) or isinstance(input, str):
            input_data = input
        elif isinstance(input, Input):
            input_data = input.data

        return input_data

    def __prepare_managed_input(
        self: "Application",
        managed_input_id: str | None,
        managed_input: ManagedInput | None,
    ) -> tuple[bool, ManagedInput | None]:
        if managed_input is not None and isinstance(managed_input, ManagedInput):
            return True, managed_input
        elif managed_input_id is not None and managed_input_id != "":
            return True, self.managed_input(managed_input_id=managed_input_id)
        else:
            return False, None

    def __extract_options_dict(
        self: "Application",
        options: Options | dict[str, str] | None = None,
        json_configurations: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """
        Auxiliary function to extract the options that will be sent to the
        application for execution.
        """

        options_dict = {}
        if options is not None:
            if isinstance(options, Options):
                options_dict = options.to_dict_cloud()

            elif isinstance(options, dict):
                for k, v in options.items():
                    if isinstance(v, str):
                        options_dict[k] = v
                        continue

                    options_dict[k] = deflated_serialize_json(v, json_configurations=json_configurations)

        return options_dict

    def __extract_run_config(
        self: "Application",
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str = None,
        configuration: RunConfiguration | dict[str, Any] | None = None,
        dir_path: str | None = None,
    ) -> RunConfiguration:
        """
        Auxiliary function to extract the run configuration that will be sent
        to the application for execution.
        """

        if configuration is not None:
            if isinstance(configuration, RunConfiguration):
                return configuration
            elif isinstance(configuration, dict):
                return RunConfiguration.from_dict(configuration)
            else:
                raise ValueError("configuration must be either a `RunConfiguration` object or a `dict`")

        configuration = RunConfiguration()
        if isinstance(input, ManagedInput):
            configuration.format = input.format

        configuration.resolve(input=input, dir_path=dir_path)

        return configuration

    def __handle_tracked_run_input(self: "Application", tracked_run: TrackedRun) -> str:
        # Get the URL to upload the input to.
        url_input = self.upload_url()

        # Handle the case where the input is being uploaded as files. We need
        # to tar them.
        input_tar_file = ""
        input_dir_path = tracked_run.input_dir_path
        if input_dir_path is not None and input_dir_path != "":
            if not os.path.exists(input_dir_path):
                raise ValueError(f"Directory {input_dir_path} does not exist.")

            if not os.path.isdir(input_dir_path):
                raise ValueError(f"Path {input_dir_path} is not a directory.")

            input_tar_file = self._package_inputs(input_dir_path)

        # Handle the case where the input is uploaded as Input or a dict.
        upload_input = tracked_run.input
        if upload_input is not None and isinstance(tracked_run.input, Input):
            upload_input = tracked_run.input.data

        # Actually uploads the input.
        try:
            self.upload_data(data=upload_input, upload_url=url_input, tar_file=input_tar_file)
        finally:
            if input_tar_file != "":
                remove_package(input_tar_file)

        return url_input.upload_id

    def __handle_tracked_output(self: "Application", tracked_run: TrackedRun) -> str | None:
        if (tracked_run.output_dir_path is None or tracked_run.output_dir_path == "") and (
            tracked_run.output is None or not tracked_run.output
        ):
            return None

        # Get the URL to upload the output to.
        url_output = self.upload_url()

        # Handle the case where the output is being uploaded as files. We need
        # to tar them.
        output_tar_file = ""
        output_dir_path = tracked_run.output_dir_path
        if output_dir_path is not None and output_dir_path != "":
            if not os.path.exists(output_dir_path):
                raise ValueError(f"Directory {output_dir_path} does not exist.")

            if not os.path.isdir(output_dir_path):
                raise ValueError(f"Path {output_dir_path} is not a directory.")

            output_tar_file = self._package_inputs(output_dir_path)

        # Handle the case where the output is uploaded as Output or a dict.
        upload_output = tracked_run.output
        if upload_output is not None and isinstance(tracked_run.output, Output):
            upload_output = tracked_run.output.to_dict()

        # Actually uploads the output.
        try:
            self.upload_data(data=upload_output, upload_url=url_output, tar_file=output_tar_file)
        finally:
            if output_tar_file != "":
                remove_package(output_tar_file)

        return url_output.upload_id

    def __handle_tracked_run_logs(self: "Application", tracked_run: TrackedRun) -> str | None:
        if tracked_run.logs is None or not tracked_run.logs:
            return None

        url_stderr = self.upload_url()
        self.upload_data(data=tracked_run.logs_text(), upload_url=url_stderr)

        return url_stderr.upload_id

    def __handle_tracked_run_statistics(self: "Application", tracked_run: TrackedRun) -> str | None:
        if tracked_run.statistics is None or not tracked_run.statistics:
            return None

        stats = tracked_run.statistics
        if isinstance(stats, Statistics):
            stats_dict = stats.to_dict()
            stats_dict = {STATISTICS_KEY: stats_dict}
        elif isinstance(stats, dict):
            stats_dict = stats
            if STATISTICS_KEY not in stats_dict:
                stats_dict = {STATISTICS_KEY: stats_dict}
        else:
            raise ValueError("tracked_run.statistics must be either a `Statistics` or `dict` object")

        url_stats = self.upload_url()
        self.upload_data(data=stats_dict, upload_url=url_stats)

        return url_stats.upload_id

    def __handle_tracked_run_metrics(self: "Application", tracked_run: TrackedRun) -> str | None:
        if tracked_run.metrics is None or not tracked_run.metrics:
            return None

        # Handle the metrics upload if provided.
        metrics = tracked_run.metrics
        if metrics is not None:
            if isinstance(metrics, dict):
                metrics_dict = metrics
            else:
                raise ValueError("tracked_run.metrics must be a `dict` object")

        url_metrics = self.upload_url()
        self.upload_data(data=metrics_dict, upload_url=url_metrics)

        return url_metrics.upload_id

    def __handle_tracked_run_assets(self: "Application", tracked_run: TrackedRun) -> str | None:
        if tracked_run.assets is None:
            return None

        assets = tracked_run.assets
        if isinstance(assets, list):
            assets_list = []
            for ix, asset in enumerate(assets):
                if isinstance(asset, Asset):
                    assets_list.append(asset.to_dict())
                elif isinstance(asset, dict):
                    assets_list.append(asset)
                else:
                    raise ValueError(f"tracked_run.assets, index {ix} must be an `Asset` or `dict` object")
            assets_dict = {ASSETS_KEY: assets_list}
        elif isinstance(assets, dict):
            assets_dict = assets
            if ASSETS_KEY not in assets_dict:
                assets_dict = {ASSETS_KEY: assets_dict}
        else:
            raise ValueError("tracked_run.assets must be either a `list[Asset]`, `list[dict]`, or `dict` object")

        url_assets = self.upload_url()
        self.upload_data(data=assets_dict, upload_url=url_assets)

        return url_assets.upload_id

    def __resolve_clone_input(
        self: "Application",
        content_format: ContentFormat,
        input: Input | dict[str, Any] | ManagedInput | BaseModel | str | None,
        input_dir_path: str | None,
        cloned_run_id: str,
    ) -> tuple[Any, str | None]:
        """
        Resolve the input and input directory path for a cloned run.

        Parameters
        ----------
        content_format : ContentFormat
            The content format of the original run, used to decide how to fetch
            or forward the input.
        input : Union[Input, dict, ManagedInput, BaseModel, str, None]
            Caller-supplied input override. When provided for a JSON run, it is
            used directly; otherwise the original run's input is fetched.
        input_dir_path : Optional[str]
            Caller-supplied directory path for multi-file input. When provided
            for a MULTI_FILE run, it is used directly; otherwise the original
            run's input files are downloaded to a temporary directory.
        cloned_run_id : str
            ID of the run being cloned, used to fetch the original input when
            no override is supplied.

        Returns
        -------
        tuple[Any, str | None]
            A ``(new_input, new_input_dir_path)`` pair ready to be forwarded to
            the new run. Exactly one of the two elements is non-``None`` (or
            both are ``None`` for unrecognised format combinations).
        """
        if content_format == ContentFormat.JSON and input:
            return input, None

        if content_format == ContentFormat.JSON and not input:
            return self.run_input(run_id=cloned_run_id), None

        if content_format == ContentFormat.MULTI_FILE and input_dir_path:
            return None, input_dir_path

        if content_format == ContentFormat.MULTI_FILE and not input_dir_path:
            tmpdirname = tempfile.mkdtemp()
            self.run_input(run_id=cloned_run_id, output_dir_path=tmpdirname)

            return None, tmpdirname

        return None, None

    def __resolve_clone_name(
        self: "Application",
        name: str | None,
        run_name: str,
        cloned_run_id: str,
    ) -> str:
        """
        Resolve the name for a cloned run.

        The name is truncated to 128 characters if it exceeds that limit. When
        no name is supplied, a default of ``"<original_name> clone"`` (or
        ``"<cloned_run_id> clone"`` when the original has no name) is used.

        Parameters
        ----------
        name : Optional[str]
            Caller-supplied name override.
        run_name : str
            Name of the original run.
        cloned_run_id : str
            ID of the run being cloned, used as a fallback base when
            ``run_name`` is empty.

        Returns
        -------
        str
            Resolved name, at most 128 characters long.
        """
        if name and len(name) <= 128:
            return name

        if name and len(name) > 128:
            return name[:128]

        suffix = " clone"
        base = run_name if run_name else cloned_run_id

        return base[: 128 - len(suffix)] + suffix

    def __resolve_clone_description(
        self: "Application",
        description: str | None,
        run_description: str,
        cloned_run_id: str,
    ) -> str:
        """
        Resolve the description for a cloned run.

        The description is truncated to 256 characters if it exceeds that
        limit. When no description is supplied, a default of
        ``"Clone of <original_description>"`` (or
        ``"Clone of <cloned_run_id>"`` when the original has no description)
        is used.

        Parameters
        ----------
        description : Optional[str]
            Caller-supplied description override.
        run_description : str
            Description of the original run.
        cloned_run_id : str
            ID of the run being cloned, used as a fallback base when
            ``run_description`` is empty.

        Returns
        -------
        str
            Resolved description, at most 256 characters long.
        """
        if description and len(description) <= 256:
            return description

        if description and len(description) > 256:
            return description[:256]

        prefix = "Clone of "
        base = run_description if run_description else cloned_run_id

        return prefix + base[: 256 - len(prefix)]

    def __resolve_clone_options(
        self: "Application",
        options: Options | dict[str, str] | None,
        metadata_options: RunOptions | None,
    ) -> Options | dict[str, str] | None:
        """
        Resolve the options for a cloned run.

        When a caller-supplied override is present it takes precedence.
        Otherwise the options are reconstructed from the original run's
        ``options_summary``. Returns ``None`` when neither source is available.

        Parameters
        ----------
        options : Optional[Union[Options, dict[str, str]]]
            Caller-supplied options override.
        metadata_options : Optional[RunOptions]
            Options metadata from the original run.

        Returns
        -------
        Options | dict[str, str] | None
            Resolved options, or ``None`` if no options are available.
        """
        if options:
            return options

        if metadata_options:
            summ = metadata_options.options_summary
            if summ:
                return {opt.name: opt.value for opt in summ}

        return None

    def __resolve_clone_run_config(
        self: "Application",
        parsed_config: RunConfiguration,
        metadata: Metadata,
        new_input: Any,
        new_input_dir_path: str | None,
    ) -> RunConfiguration:
        """
        Build a :class:`RunConfiguration` for a cloned run.

        Fields present in ``parsed_config`` (derived from the caller's
        overrides) take precedence over those stored in ``metadata`` (the
        original run's values). Queuing settings (``disabled`` and
        ``priority``) are handled independently so that only the field being
        overridden is changed.

        Parameters
        ----------
        parsed_config : RunConfiguration
            Configuration extracted from the caller's arguments via
            ``__extract_run_config``.
        metadata : Metadata
            Metadata of the original run, providing fallback values for each
            configuration field.
        new_input : Any
            Resolved input for the new run, forwarded to
            ``RunConfiguration.resolve``.
        new_input_dir_path : Optional[str]
            Resolved input directory path for the new run, forwarded to
            ``RunConfiguration.resolve``.

        Returns
        -------
        RunConfiguration
            Fully resolved configuration ready to be passed to
            ``__new_run``.
        """
        new_run_config = RunConfiguration()

        new_run_config.execution_class = parsed_config.execution_class or metadata.execution_class
        new_run_config.format = parsed_config.format if parsed_config.format is not None else metadata.format
        new_run_config.run_type = parsed_config.run_type if parsed_config.run_type is not None else metadata.run_type
        new_run_config.secrets_collection_id = parsed_config.secrets_collection_id or metadata.secrets_collection_id

        # Resolve queuing.disabled: prefer the caller's value, fall back to metadata.
        queuing = parsed_config.queuing
        if queuing is not None and queuing.disabled is not None:
            disabled = queuing.disabled
        else:
            disabled = metadata.queuing_disabled

        if disabled is not None:
            if new_run_config.queuing is None:
                new_run_config.queuing = RunQueuing(disabled=disabled)
            else:
                new_run_config.queuing.disabled = disabled

        # Resolve queuing.priority: prefer the caller's value, fall back to metadata.
        if queuing is not None and queuing.priority is not None:
            priority = queuing.priority
        else:
            priority = metadata.queuing_priority

        if priority is not None:
            if new_run_config.queuing is None:
                new_run_config.queuing = RunQueuing(priority=priority)
            else:
                new_run_config.queuing.priority = priority

        # Resolve integration_id: prefer the caller's value, fall back to metadata.
        if parsed_config.integration_id:
            new_run_config.integration_id = parsed_config.integration_id
        elif metadata.integration:
            new_run_config.integration_id = metadata.integration.integration_id

        new_run_config.resolve(input=new_input, dir_path=new_input_dir_path)

        return new_run_config

    def __resolve_clone_managed_input_id(
        self: "Application",
        managed_input_id: str | None,
        tracking: RunTrackingMetadata | None,
    ) -> str | None:
        """
        Resolve the managed input ID for a cloned run.

        Returns the caller-supplied override when present; otherwise falls back
        to the ``input_id`` recorded in the original run's tracking metadata.
        Returns ``None`` when neither source is available.

        Parameters
        ----------
        managed_input_id : Optional[str]
            Caller-supplied managed input ID override.
        tracking : Optional[RunTrackingMetadata]
            Tracking metadata of the original run.

        Returns
        -------
        str | None
            Resolved managed input ID, or ``None`` if not applicable.
        """
        if managed_input_id:
            return managed_input_id

        if tracking is not None and tracking.input_id:
            return tracking.input_id

        return None


def _process_information_comparison(
    run_id: str,
    run_info: RunInformation,
    compared_info: dict[str, ComparisonValues],
) -> dict[str, ComparisonValues]:
    """
    Auxiliary function to process the run information of a run and make nice
    comparisons of the different fields.
    """

    info_dict = run_info.to_dict()
    for k, v in info_dict.items():
        if k in {"metadata", "console_url"}:
            continue

        compared_info[k].values[run_id] = v

    return compared_info


def _process_metadata_comparison(
    run_id: str,
    metadata: Metadata,
    compared_metadata: dict[str, ComparisonValues],
) -> dict[str, ComparisonValues]:
    """
    Auxiliary function to process the metadata of a run and make nice
    comparisons of the different fields.
    """

    meta_dict = metadata.to_dict()
    for key, value in meta_dict.items():
        if key in {"metrics", "options"}:
            continue
        elif key == "format":
            compared_metadata["content_format"].values[run_id] = metadata.content_format.value
        elif key == "integration":
            integ_dict = value
            for k, v in integ_dict.items():
                compared_metadata[k].values[run_id] = v
        elif key == "run_type":
            compared_metadata[key].values[run_id] = metadata.run_type.run_type.value
        elif key == "tracking":
            track_dict = value
            for k, v in track_dict.items():
                compared_metadata[k].values[run_id] = v
        elif key == "status_v2":
            compared_metadata["status"].values[run_id] = metadata.status_v2.value
        else:
            compared_metadata[key].values[run_id] = value

    return compared_metadata
