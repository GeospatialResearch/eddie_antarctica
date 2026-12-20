# -*- coding: utf-8 -*-
# Copyright © 2021-2026 Geospatial Research Institute Toi Hangarau
# LICENSE: https://github.com/GeospatialResearch/eddie_antarctica/blob/master/LICENSE
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.


"""Checks for the demo chat's glue: the Terria link it builds and the tool results it reads. No model or network."""
import asyncio
import json
import urllib.parse

import chat

ITEM = {"type": "wms", "name": "Sea ice concentration -- week 1 (2026-12-10)", "layers": "sic_forecast_week1_raw"}


def test_terria_link_adds_and_turns_on_every_mapped_layer() -> None:
    """Terria reads #start= init data: each item is in the catalog and its id is on the workbench."""
    smoothed = {**ITEM, "layers": "sic_forecast_week1"}  # Raw and Smoothed of one week share a name.
    url = chat.terria_link([ITEM, smoothed, ITEM])
    assert url.startswith(f"{chat.TERRIA_URL}/#start=")
    start = json.loads(urllib.parse.unquote(url.split("#start=", 1)[1]))
    (source,) = start["initSources"]
    assert [item["layers"] for item in source["catalog"]] == ["sic_forecast_week1_raw", "sic_forecast_week1"]
    assert source["workbench"] == [item["id"] for item in source["catalog"]] and len(set(source["workbench"])) == 2


def test_tool_text_reads_each_shape_the_sdk_hands_over() -> None:
    """A plain string, a text dict, or a list of text dicts all give their text; anything else gives None."""
    for result in ["x", {"type": "text", "text": "x"}, [{"type": "text", "text": "x"}]]:
        assert chat.tool_text(result) == "x"
    assert chat.tool_text([]) is None and chat.tool_text({"type": "image"}) is None


def test_a_reply_that_is_not_a_csv_draws_no_chart() -> None:
    """A query_point answer that only looks like a CSV leaves the chart alone instead of failing the turn."""
    class Tool:  # pylint: disable=too-few-public-methods
        """Stands in for the SDK's tool, which the hook reads only the name of."""

        name = "query_point"

    collect = chat.Collect()
    asyncio.run(collect.on_tool_end(None, None, Tool(), "Time is not available for this layer"))
    assert collect.series is None
    asyncio.run(collect.on_tool_end(None, None, Tool(), "Time (UTC),Sea ice\n2026-12-10T00:00:00Z,0.7\n"))
    assert list(collect.series["value"]) == [0.7]
