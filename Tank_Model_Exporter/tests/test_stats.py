from tank_exporter.stats import extract_stats


def test_vehicle_values_override_shared_and_shots_survive(tmp_path):
    (tmp_path / 'components').mkdir()
    (tmp_path / 'components' / 'guns.xml').write_text(
        '<r><shared><g><reloadTime>7</reloadTime><pitchLimits>-20 5</pitchLimits>'
        '<shots><ap><speed>1500</speed></ap></shots></g></shared></r>')
    (tmp_path / 'tank.xml').write_text(
        '<r><hull><maxHealth>1000</maxHealth></hull><turrets0><t><maxHealth>200</maxHealth><guns>'
        '<g>shared<reloadTime>5.6</reloadTime><pitchLimits>-17 6</pitchLimits><shots><ap>shared</ap></shots></g>'
        '</guns></t></turrets0></r>')
    stats = extract_stats(tmp_path / 'tank.xml')
    assert stats['hitPoints'] == 1200
    assert stats['gun']['reloadTime'] == 5.6
    assert stats['gunElevationDeg'] == {'up': 17, 'down': 6}
    assert stats['shells'][0]['speed'] == 1500
