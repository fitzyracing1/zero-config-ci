require "minitest/autorun"
require_relative "../lib/add"

class AddTest < Minitest::Test
  def test_deliberately_failing
    assert_equal 6, Sample.add(2, 3)
  end
end
