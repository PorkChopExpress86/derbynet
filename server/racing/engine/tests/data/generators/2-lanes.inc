<?php
// From website/inc/generators/2-lanes.inc: its calls for 2, 3, 8 and 100 cars (#824).
make_scheduler_data(2, 2, array(array(1),array(1)),
  array(array(1,0),
        array(0,1)),
  array(array(0,1),
        array(1,0)));
make_scheduler_data(2, 3, array(array(2),array(1)),
  array(array(0,2,1),
        array(2,0,1)),
  array(array(0,1,2),
        array(0,2,1)));
make_scheduler_data(2, 8, array(array(3),array(2),array(1)),
  array(array(4,6,2,3,7,0,5,1)),
  array(array(6,4,5,1,2,0,7,3)),
  array(array(3,6,0,4,1,5,2,7)));
make_scheduler_data(2, 100, array(array(12),array(11),array(10),array(9),array(8),array(7),array(6),array(5),array(4),array(3),array(2),array(1)));

?>
