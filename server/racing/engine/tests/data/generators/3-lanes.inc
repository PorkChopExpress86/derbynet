<?php
// From website/inc/generators/3-lanes.inc: its first two calls (#824).
make_scheduler_data(3, 3, array(array(2,2),array(1,1)),
  array(array(0,1,2),
        array(0,2,1)),
  array(array(1,2,0),
        array(0,1,2)));
make_scheduler_data(3, 4, array(array(3,3),array(1,1)),
  array(array(2,3,0,1),
        array(1,2,3,0)),
  array(array(2,0,3,1),
        array(1,3,2,0)));

?>
