-- Links between files point at the repository, because the PDF holds only some of them.
local base = "https://github.com/reaandrew/vllm-aws-spot/blob/main/"

function Link(link)
  if not link.target:match("^%a[%w+.-]*:") and not link.target:match("^#") then
    link.target = base .. pandoc.path.normalize(link.target):gsub("[^/]+/%.%./", "")
  end
  return link
end

-- Columns without an alignment would be centred.
function Table(table)
  for _, column in ipairs(table.colspecs) do
    if column[1] == pandoc.AlignDefault then column[1] = pandoc.AlignLeft end
  end
  return table
end
