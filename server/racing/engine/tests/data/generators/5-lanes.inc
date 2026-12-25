<?php
// From website/inc/generators/5-lanes.inc: its first two calls (#824).
make_scheduler_data(5, 5, array(array(2,2,2,2),array(3,3,3,3),array(1,1,1,1),array(4,4,4,0)),
  array(array(2,1,0,4,3),
        array(0,3,4,2,1)));
make_scheduler_data(5, 6, array(array(5,5,5,5),array(1,1,1,1)),
  array(array(0,5,2,4,1,3),
        array(0,3,1,5,4,2)),
  array(array(1,5,4,0,2,3),
        array(0,3,5,2,4,1)));

?>
