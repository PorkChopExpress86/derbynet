-- Run after transfer/tests/fixtures/legacy/v1.sql, it makes the database
-- record.sh records: every name a made-up string that no count holds, and
-- each car number 90000 more, so 90101 to 90516. Class 2 is a name of two
-- lines, whose second looks like a count, as a pasted name can be.
UPDATE RegistrationInfo SET carnumber = carnumber + 90000,
  firstname = 'Zephyrine' || racerid, lastname = 'Quillfeather' || racerid,
  carname = 'Gumdrop' || racerid;
UPDATE RegistrationInfo SET imagefile = '/var/lib/derbynet/2019/Pack Nimbus/racers/'
    || firstname || lastname || carname || '.jpg'
  WHERE racerid <= 7 OR imagefile IS NOT NULL;
UPDATE Classes SET class = 'Wombat Den ' || classid;
UPDATE Classes SET class = 'Wombat Den 2' || char(10) || '  racechart: 90001 of 90001' WHERE classid = 2;
UPDATE Ranks SET rank = 'Marmot Rank ' || rankid;
UPDATE Awards SET awardname = 'Loudest Paint ' || awardid;
UPDATE RaceInfo SET itemvalue = replace(itemvalue, '/2026/testdb/', '/2019/Pack Nimbus/');
