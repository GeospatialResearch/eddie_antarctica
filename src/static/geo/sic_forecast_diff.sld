<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" version="1.0.0" xmlns:gml="http://www.opengis.net/gml"
                       xmlns:ogc="http://www.opengis.net/ogc" xmlns:sld="http://www.opengis.net/sld">
    <UserLayer>
        <sld:LayerFeatureConstraints>
            <sld:FeatureTypeConstraint/>
        </sld:LayerFeatureConstraints>
        <sld:UserStyle>
            <sld:Name>sic_forecast_diff</sld:Name>
            <sld:FeatureTypeStyle>
                <sld:Rule>
                    <sld:RasterSymbolizer>
                        <sld:ChannelSelection>
                            <sld:GrayChannel>
                                <sld:SourceChannelName>1</sld:SourceChannelName>
                            </sld:GrayChannel>
                        </sld:ChannelSelection>
                        <sld:ColorMap type="ramp">
                            <!-- A ramp blends between entries. Anything below -101, no data included, stays clear.
                                 Within 5 points stays clear too: open water is 0 on both, so it covers most of the ocean. -->
                            <sld:ColorMapEntry color="#b2182b" label="No data" quantity="-101" opacity="0"/>
                            <sld:ColorMapEntry color="#b2182b" quantity="-100"/>
                            <sld:ColorMapEntry color="#b2182b" label="Forecast 30+% points lower" quantity="-30"/>
                            <sld:ColorMapEntry color="#ef8a62" label="15% points lower" quantity="-15"/>
                            <sld:ColorMapEntry color="#fddbc7" label="6% points lower" quantity="-6"/>
                            <sld:ColorMapEntry color="#fddbc7" label="Within 5% points: clear" quantity="-5" opacity="0"/>
                            <sld:ColorMapEntry color="#d1e5f0" quantity="5" opacity="0"/>
                            <sld:ColorMapEntry color="#d1e5f0" label="6% points higher" quantity="6"/>
                            <sld:ColorMapEntry color="#67a9cf" label="15% points higher" quantity="15"/>
                            <sld:ColorMapEntry color="#2166ac" label="Forecast 30+% points higher" quantity="30"/>
                        </sld:ColorMap>
                    </sld:RasterSymbolizer>
                </sld:Rule>
            </sld:FeatureTypeStyle>
        </sld:UserStyle>
    </UserLayer>
</StyledLayerDescriptor>
