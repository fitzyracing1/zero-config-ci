using Xunit;

namespace Sample;

public class AddTests
{
    [Fact]
    public void Adds()
    {
        Assert.Equal(5, Add.Sum(2, 3));
    }
}
