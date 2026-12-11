"""Defines the PyWPS process that maps one published week of the sea ice forecast, as Otakaro's MedusaProcessService."""
from pywps import ComplexOutput, Format, LiteralInput, Process, WPSRequest
from pywps.app.Common import Metadata
from pywps.response.execute import ExecuteResponse

from eddie_antarctica.config import EnvVariable
from eddie_antarctica.sea_ice.model.sic_data_from_nc import latest_forecast
from eddie_antarctica.sea_ice.sea_ice_forecast_layer import DISPLAY_LABELS, catalog_item, week_date


class SeaIceForecastProcessService(Process):
    """Class representing a WebProcessingService process that maps one week of the sea ice forecast."""

    def __init__(self) -> None:
        """Define inputs and outputs of the WPS process, and assign process handler."""
        inputs = [
            LiteralInput("week", "Forecast week (1-8)", data_type="integer", default=8,
                         allowed_values=list(range(1, 9))),
            LiteralInput("display", "Display", data_type="string", default="Raw 1° cells",
                         allowed_values=list(DISPLAY_LABELS)),
        ]
        outputs = [
            ComplexOutput("seaIceForecast", "Sea ice concentration forecast",
                          supported_formats=[Format("application/vnd.terriajs.catalog-member+json")]),
        ]
        super().__init__(
            self._handler,
            identifier="sea_ice_forecast",
            title="Sea ice concentration forecast",
            abstract="Map one week of the 8-week sea ice concentration forecast. Click the map to chart all 8 weeks.",
            inputs=inputs,
            outputs=outputs,
            # The handler only points at a layer the weekly forecast run already published, so agents may run
            # it unattended. The role is the wire constant agent adapters read; change it with them.
            metadata=[Metadata("read", role="urn:eddie:agent-effects")],
            store_supported=True
        )

    @staticmethod
    def _handler(request: WPSRequest, response: ExecuteResponse) -> None:
        """
        Process handler: hand Terria the requested week's layer, which the weekly forecast run already published.

        Parameters
        ----------
        request : WPSRequest
            The WPS request, containing input parameters.
        response : ExecuteResponse
            The WPS response, containing output data.
        """
        week = request.inputs["week"][0].data
        forecast = latest_forecast(EnvVariable.FORECAST_NETCDF_DIR) or EnvVariable.FORECAST_NETCDF_LATEST
        date = week_date(forecast, week)
        response.outputs["seaIceForecast"].data = catalog_item(
            week, date,
            geoserver_url=EnvVariable.EDDIE_PUBLIC_URL or f"{EnvVariable.GEOSERVER_HOST}:{EnvVariable.GEOSERVER_PORT}",
            backend_url=EnvVariable.BACKEND_URL,
            interpolation=DISPLAY_LABELS[request.inputs["display"][0].data],
        )
