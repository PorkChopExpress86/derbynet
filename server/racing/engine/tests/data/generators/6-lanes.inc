<?php
// From website/inc/generators/6-lanes.inc: its first two calls (#824).
make_scheduler_data(6, 6, array(array(5,5,5,5,5),array(1,1,1,1,1)),
  array(array(2,1,5,3,4,0),
        array(0,3,5,1,2,4)),
  array(array(3,5,0,1,4,2),
        array(0,5,1,3,2,4)));
make_scheduler_data(6, 7, array(array(2,2,2,2,2),array(5,5,5,5,5)),
  array(array(0,2,3,6,4,1,5),
        array(4,1,2,0,5,6,3)),
  array(array(4,1,6,2,0,3,5),
        array(6,4,5,2,3,1,0)));

?>
