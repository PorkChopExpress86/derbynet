<?php
// From website/inc/generators/4-lanes.inc: its first two calls (#824).
make_scheduler_data(4, 4, array(array(3,3,3),array(1,1,1)),
  array(array(2,0,1,3),
        array(2,3,1,0)),
  array(array(1,2,3,0),
        array(2,0,1,3)));
make_scheduler_data(4, 5, array(array(2,2,2),array(3,3,3)),
  array(array(1,0,3,4,2),
        array(2,1,4,3,0)),
  array(array(2,0,3,4,1),
        array(3,0,1,2,4)));

?>
