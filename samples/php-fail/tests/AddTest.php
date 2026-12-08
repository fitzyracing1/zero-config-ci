<?php

namespace Sample\Tests;

use PHPUnit\Framework\TestCase;
use Sample\Add;

final class AddTest extends TestCase
{
    public function testDeliberatelyFailing(): void
    {
        $this->assertSame(6, Add::add(2, 3));
    }
}
