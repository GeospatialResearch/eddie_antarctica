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
                            <!-- A ramp blends between entries: the same colour on both sides of -30 and 30 holds it
                                 beyond them, and paired entries at +-5.5 cut a clear band from -5 to 5. -->
                            <sld:ColorMapEntry color="#b2182b" label="No data" quantity="-32768" opacity="0"/>
                            <sld:ColorMapEntry color="#b2182b" quantity="-32767"/>
                            <sld:ColorMapEntry color="#b2182b" label="Forecast 30+ % points too low" quantity="-30"/>
                            <sld:ColorMapEntry color="#ef8a62" label="15 % points too low" quantity="-15"/>
                            <sld:ColorMapEntry color="#fddbc7" label="5 % points too low" quantity="-5.5"/>
                            <sld:ColorMapEntry color="#fddbc7" quantity="-5.5" opacity="0"/>
                            <sld:ColorMapEntry color="#d1e5f0" quantity="5.5" opacity="0"/>
                            <sld:ColorMapEntry color="#d1e5f0" label="5 % points too high" quantity="5.5"/>
                            <sld:ColorMapEntry color="#67a9cf" label="15 % points too high" quantity="15"/>
                            <sld:ColorMapEntry color="#2166ac" label="Forecast 30+ % points too high" quantity="30"/>
                        </sld:ColorMap>
                    </sld:RasterSymbolizer>
                </sld:Rule>
            </sld:FeatureTypeStyle>
        </sld:UserStyle>
    </UserLayer>
</StyledLayerDescriptor>
