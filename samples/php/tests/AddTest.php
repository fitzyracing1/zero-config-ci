<?php

namespace Sample\Tests;

use PHPUnit\Framework\TestCase;
use Sample\Add;

final class AddTest extends TestCase
{
    public function testAdds(): void
    {
        $this->assertSame(5, Add::add(2, 3));
    }
}
