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
                            <sld:ColorMapEntry color="#000000" label="No data" quantity="-100" opacity="0"/>
                            <sld:ColorMapEntry color="#b2182b" label="Forecast 30+ % points too low" quantity="-30"/>
                            <sld:ColorMapEntry color="#ef8a62" label="15 to 30 % points too low" quantity="-15"/>
                            <sld:ColorMapEntry color="#fddbc7" label="5 to 15 % points too low" quantity="-5"/>
                            <sld:ColorMapEntry color="#f7f7f7" label="Within 5 % points" quantity="6" opacity="0"/>
                            <sld:ColorMapEntry color="#d1e5f0" label="5 to 15 % points too high" quantity="16"/>
                            <sld:ColorMapEntry color="#67a9cf" label="15 to 30 % points too high" quantity="31"/>
                            <sld:ColorMapEntry color="#2166ac" label="Forecast 30+ % points too high" quantity="101"/>
                        </sld:ColorMap>
                    </sld:RasterSymbolizer>
                </sld:Rule>
            </sld:FeatureTypeStyle>
        </sld:UserStyle>
    </UserLayer>
</StyledLayerDescriptor>
