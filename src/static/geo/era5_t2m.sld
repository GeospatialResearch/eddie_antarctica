<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" version="1.0.0" xmlns:gml="http://www.opengis.net/gml"
                       xmlns:ogc="http://www.opengis.net/ogc" xmlns:sld="http://www.opengis.net/sld">
    <UserLayer>
        <sld:LayerFeatureConstraints>
            <sld:FeatureTypeConstraint/>
        </sld:LayerFeatureConstraints>
        <sld:UserStyle>
            <sld:Name>era5_t2m</sld:Name>
            <sld:FeatureTypeStyle>
                <sld:Rule>
                    <sld:RasterSymbolizer>
                        <sld:ChannelSelection>
                            <sld:GrayChannel>
                                <sld:SourceChannelName>1</sld:SourceChannelName>
                            </sld:GrayChannel>
                        </sld:ChannelSelection>
                        <sld:ColorMap type="ramp">
                            <sld:ColorMapEntry color="#313695" label="-70 °C" quantity="203.15"/>
                            <sld:ColorMapEntry color="#4575b4" label="-60 °C" quantity="213.15"/>
                            <sld:ColorMapEntry color="#74add1" label="-50 °C" quantity="223.15"/>
                            <sld:ColorMapEntry color="#abd9e9" label="-40 °C" quantity="233.15"/>
                            <sld:ColorMapEntry color="#e0f3f8" label="-30 °C" quantity="243.15"/>
                            <sld:ColorMapEntry color="#ffffbf" label="-20 °C" quantity="253.15"/>
                            <sld:ColorMapEntry color="#fee090" label="-10 °C" quantity="263.15"/>
                            <sld:ColorMapEntry color="#fdae61" label="0 °C" quantity="273.15"/>
                            <sld:ColorMapEntry color="#f46d43" label="10 °C" quantity="283.15"/>
                            <sld:ColorMapEntry color="#a50026" label="20 °C" quantity="293.15"/>
                        </sld:ColorMap>
                    </sld:RasterSymbolizer>
                </sld:Rule>
            </sld:FeatureTypeStyle>
        </sld:UserStyle>
    </UserLayer>
</StyledLayerDescriptor>
