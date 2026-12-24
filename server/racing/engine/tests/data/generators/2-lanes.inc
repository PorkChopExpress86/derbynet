<?php
// From website/inc/generators/2-lanes.inc: its first two calls (#824).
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

?>
