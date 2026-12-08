using Xunit;

namespace Sample.Tests;

public class AddTests
{
    [Fact]
    public void DeliberatelyFailing()
    {
        Assert.Equal(6, Add.Sum(2, 3));
    }
}
