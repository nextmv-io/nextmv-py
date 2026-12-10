"""
Application mixin for retrieving input validation rules.
"""

from typing import TYPE_CHECKING, Any

import requests

from nextmv.cloud.application._utils import _is_not_exist_error

if TYPE_CHECKING:
    from . import Application


class ApplicationInputValidationMixin:
    """
    Mixin class for retrieving the input validation rules of an application.
    """

    def input_validation(
        self: "Application",
        instance_id: str | None = None,
        version_id: str | None = None,
    ) -> dict[str, Any] | None:
        """
        Get the input validation rules that apply to runs of an instance or a
        version.

        The rules are the `configuration.content.validation` section of the
        app manifest that was pushed with the version. If neither an instance
        nor a version is given, the application's default instance is used,
        falling back to the `latest` instance.

        Parameters
        ----------
        instance_id : Optional[str], default=None
            ID of the instance whose rules to retrieve.
        version_id : Optional[str], default=None
            ID of the version whose rules to retrieve. Cannot be combined with
            `instance_id`.

        Returns
        -------
        Optional[dict[str, Any]]
            The validation rules, or `None` if the instance or version has no
            rules.

        Raises
        ------
        ValueError
            If both `instance_id` and `version_id` are given.
        requests.HTTPError
            If the response status code is not 2xx, except for 404, which
            means that there are no rules.

        Examples
        --------
        >>> rules = app.input_validation(instance_id="prod")
        >>> rules["enforce"] if rules else None
        'block'
        """

        if instance_id is not None and version_id is not None:
            raise ValueError("Only one of instance_id and version_id can be given.")

        if version_id is not None:
            endpoint = f"{self.endpoint}/versions/{version_id}/input-validation"
        else:
            if instance_id is None:
                instance_id = self.default_instance_id
            if instance_id is None:
                instance_id = self.get(client=self.client, id=self.id).default_instance_id
            endpoint = f"{self.endpoint}/instances/{instance_id or 'latest'}/input-validation"

        try:
            response = self.client.request(method="GET", endpoint=endpoint)
        except requests.HTTPError as e:
            if _is_not_exist_error(e):
                return None
            raise e

        return response.json()
