<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" version="1.0.0" xmlns:gml="http://www.opengis.net/gml"
                       xmlns:ogc="http://www.opengis.net/ogc" xmlns:sld="http://www.opengis.net/sld">
    <UserLayer>
        <sld:LayerFeatureConstraints>
            <sld:FeatureTypeConstraint/>
        </sld:LayerFeatureConstraints>
        <sld:UserStyle>
            <sld:Name>era5_msl</sld:Name>
            <sld:FeatureTypeStyle>
                <sld:Rule>
                    <sld:RasterSymbolizer>
                        <sld:ChannelSelection>
                            <sld:GrayChannel>
                                <sld:SourceChannelName>1</sld:SourceChannelName>
                            </sld:GrayChannel>
                        </sld:ChannelSelection>
                        <sld:ColorMap type="ramp">
                            <sld:ColorMapEntry color="#3f007d" label="940 hPa" quantity="94000"/>
                            <sld:ColorMapEntry color="#6a51a3" label="960 hPa" quantity="96000"/>
                            <sld:ColorMapEntry color="#9e9ac8" label="980 hPa" quantity="98000"/>
                            <sld:ColorMapEntry color="#f7f7f7" label="1000 hPa" quantity="100000"/>
                            <sld:ColorMapEntry color="#fdae6b" label="1020 hPa" quantity="102000"/>
                            <sld:ColorMapEntry color="#d94801" label="1040 hPa" quantity="104000"/>
                        </sld:ColorMap>
                    </sld:RasterSymbolizer>
                </sld:Rule>
            </sld:FeatureTypeStyle>
        </sld:UserStyle>
    </UserLayer>
</StyledLayerDescriptor>
